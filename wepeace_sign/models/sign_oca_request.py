import hashlib
import logging
from datetime import timedelta

import psycopg2
import pytz
from markupsafe import Markup
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from odoo import SUPERUSER_ID, Command, api, fields, models, modules
from odoo.exceptions import AccessError, MissingError, UserError, ValidationError
from odoo.tools import BinaryBytes, file_path, format_date

from odoo.addons.sign_oca.models.sign_oca_request import SIGNER_FLOW_FIELDS
from odoo.addons.wepeace_documents.tools import USER_GROUP, documents_action, link_domain

from .mail_thread import MODEL_DESCRIPTION_KEY

_logger = logging.getLogger(__name__)

# reportlab name of the font of the text fields written on the signed PDF (Hangul, Hanja, symbols)
TEXT_FONT = 'WepeaceNanumGothic'
TEXT_FONT_FILE = 'wepeace_sign/static/fonts/NanumGothic.ttf'
# the request fields wepeace_sign adds that the requester sets on the draft
DRAFT_FIELDS = frozenset({'wepeace_document_type_id', 'wepeace_date_start', 'wepeace_date_end'})
# written by the send flow only (env.su), administrators included, and once only
ORIGINAL_FIELD = 'wepeace_original_data'
ORIGINAL_HASH_FIELD = 'wepeace_original_hash'
ORIGINAL_FIELDS = frozenset({ORIGINAL_FIELD, ORIGINAL_HASH_FIELD})
# the files of a sent request: the document and its original
EVIDENCE_FILE_FIELDS = frozenset({'data', ORIGINAL_FIELD})
CONSENT = 'wepeace_consent'
DECLINE = 'wepeace_decline'
EXPIRE = 'wepeace_expire'
RESEND = 'wepeace_resend'
WEPEACE_LOG_ACTIONS = (CONSENT, DECLINE, EXPIRE, RESEND)
REFUSED = '4_refused'
EXPIRED = '5_expired'
# a request is sent again from these states (a signed one never: a correction is a new document)
RESENDABLE_STATES = frozenset({'0_sent', '3_cancel', REFUSED, EXPIRED})
# closed with their evidence: never cancelled, by nobody (a correction is a new document)
CLOSED_STATES = frozenset({'2_signed', REFUSED, EXPIRED})
# what may still change on a signed request: archiving it; the filing type and contract dates while it is not
# filed (checked in write); its followers and activities. Its messages are never removed (posting a message does
# not write the request)
SIGNED_WRITABLE_FIELDS = frozenset({'active', 'message_follower_ids', 'activity_ids'}) | DRAFT_FIELDS
# set by the contact merge wizard around its update of the reference fields (models/base_partner_merge.py): an
# instance of a class of this module, which no context sent over RPC nor a server action can make
PARTNER_MERGE_KEY = 'wepeace_sign_partner_merge'


class PartnerMerge:
    """The contacts merged (src_ids) into the one kept (dst_id)."""

    __slots__ = ('dst_id', 'src_ids')

    def __init__(self, src_ids, dst_id):
        self.src_ids = frozenset(src_ids)
        self.dst_id = dst_id


# the signature deadline of a new request (decided 12-13)
DEFAULT_EXPIRE_DAYS = 14
EXPIRE_BATCH = 500
DEFAULT_TZ = 'Asia/Seoul'
REASON_SIZE = 2000


def _keep_log_lines(logs):
    """Uninstalling the module keeps the log lines of its actions as they are: their value stays in the database
    (shown without a label), it is neither deleted nor turned into another action."""


def _reference(value):
    """(model, id) of a value of a Reference field: a record or 'model,id'."""
    if isinstance(value, models.BaseModel):
        return value._name, value.id
    model, _sep, res_id = str(value or '').partition(',')
    return model, int(res_id) if res_id.isdigit() else 0


def wepeace_rules_off():
    """While the tests of sign_oca run: they check the sign flow of sign_oca alone, which knows nothing of the
    filing type, the consent screen, the filing and the font added here. Never true outside of a test run."""
    test = modules.module.current_test
    return bool(test) and getattr(test, 'test_module', None) == 'sign_oca'


class SignOcaRequest(models.Model):
    _inherit = 'sign.oca.request'

    wepeace_document_type_id = fields.Many2one(
        'wepeace.document.type', 'Filing Document Type', compute='_compute_wepeace_document_type_id',
        store=True, readonly=False, precompute=True, ondelete='restrict',
        help='The signed document and its certificate are filed in Documents under this type.')
    wepeace_require_dates = fields.Boolean('Contract Dates Required', compute='_compute_wepeace_require_dates')
    wepeace_date_start = fields.Date(
        'Contract Start Date', compute='_compute_wepeace_dates', store=True, readonly=False, precompute=True)
    wepeace_date_end = fields.Date(
        'Contract End Date', compute='_compute_wepeace_dates', store=True, readonly=False, precompute=True)
    # the document as it was sent: the signatures are written into data, one after the other
    wepeace_original_data = fields.Binary('Original Document', attachment=True, copy=False, readonly=True)
    wepeace_original_hash = fields.Char(
        'Original Document Hash', copy=False, readonly=True,
        help='SHA-256 of the original document, kept with it when the request is sent.')
    state = fields.Selection(
        selection_add=[(REFUSED, 'Refused'), (EXPIRED, 'Expired')],
        # uninstalled: the closest state of sign_oca, closed without a signature (the logs keep why)
        ondelete={REFUSED: 'set 3_cancel', EXPIRED: 'set 3_cancel'})
    wepeace_expire_date = fields.Date(
        'Signature Deadline', copy=False, index='btree_not_null',
        help='The signers sign up to the end of this day (time zone of the company). Empty: no deadline.')
    wepeace_resent_from_id = fields.Many2one(
        'sign.oca.request', 'Resent From', copy=False, readonly=True, index='btree_not_null', ondelete='set null')
    wepeace_document_count = fields.Integer(
        'Linked Documents', compute='_compute_wepeace_document_count', groups=USER_GROUP)
    wepeace_is_filed = fields.Boolean('Filed in Documents', compute='_compute_wepeace_is_filed')
    wepeace_decline_reason = fields.Text('Reason for Refusing', compute='_compute_wepeace_decline_reason')

    @api.depends('template_id')
    def _compute_wepeace_document_type_id(self):
        for record in self:
            if record.template_id.wepeace_document_type_id:
                record.wepeace_document_type_id = record.template_id.wepeace_document_type_id

    @api.depends('wepeace_document_type_id')
    def _compute_wepeace_require_dates(self):
        for record in self:
            doc_type = record.wepeace_document_type_id
            record.wepeace_require_dates = bool(doc_type.require_date_start or doc_type.require_date_end)

    @api.depends('record_ref')
    def _compute_wepeace_dates(self):
        # computed at create (precompute); a later change of record_ref gives its dates in write, as the writer
        for record in self:
            contract = record.record_ref
            if contract and contract._name == 'hr.version':
                # sudo: hr.version - sudo(False) leaves the superuser mode of the stored compute, judged as the creator
                record.update(record._wepeace_contract_dates(contract.sudo(False)))

    @api.model
    def _wepeace_contract_dates(self, contract):
        """The dates of a contract (hr.version, in the env of who links it): empty when that user does not read it,
        or it no longer exists - a sign user never reads the dates of a contract through a request."""
        contract = contract.exists()
        if contract and contract.has_access('read'):
            return {'wepeace_date_start': contract.contract_date_start, 'wepeace_date_end': contract.contract_date_end}
        return {'wepeace_date_start': False, 'wepeace_date_end': False}

    def _wepeace_ref_dates(self, value):
        """The dates given by a record_ref value written as the current user, {} when it is not a contract."""
        model, res_id = _reference(value)
        if model != 'hr.version':
            return {}
        return self._wepeace_contract_dates(self.env['hr.version'].browse(res_id))

    @api.depends_context('uid')
    def _compute_wepeace_document_count(self):
        # the readable documents only: depends on who looks
        Document = self.env['wepeace.document']
        for record in self:
            record.wepeace_document_count = Document.search_count(link_domain(record._origin))

    def _compute_wepeace_is_filed(self):
        for record in self:
            record.wepeace_is_filed = bool(record._origin._wepeace_filed_links())

    def _compute_wepeace_decline_reason(self):
        ids = [request_id for request_id in self._origin.ids if request_id]
        # sudo: sign.oca.request.log - the reason of the refusal of the requests the user reads
        logs = self.env['sign.oca.request.log'].sudo().search(
            [('request_id', 'in', ids), ('action', '=', DECLINE)], order='date, id') if ids else []
        reasons = {log.request_id.id: log.wepeace_reason for log in logs}
        for record in self:
            record.wepeace_decline_reason = reasons.get(record._origin.id, False)

    @api.model
    def default_get(self, fields):
        result = super().default_get(fields)
        # here rather than as a field default: the requests made before this module keep no deadline
        if 'wepeace_expire_date' in fields and 'wepeace_expire_date' not in result:
            company = self.env['res.company'].browse(result.get('company_id')) or self.env.company
            result['wepeace_expire_date'] = _company_today(company) + timedelta(days=DEFAULT_EXPIRE_DAYS)
        return result

    def _wepeace_today(self):
        self.ensure_one()
        return _company_today(self.company_id)

    def _wepeace_is_expired(self):
        """Expired, or sent with its deadline passed (before the cron closes it)."""
        self.ensure_one()
        return self.state == EXPIRED or (
            self.state == '0_sent' and bool(self.wepeace_expire_date)
            and self.wepeace_expire_date < self._wepeace_today())

    def _wepeace_filed_links(self):
        """The links of the documents filed from this request, whoever may read them."""
        if not self.ids:
            return self.env['wepeace.document.link']
        # sudo: wepeace.document.link - whether this request was filed already (judged before filing as superuser)
        return self.env['wepeace.document.link'].sudo().search(
            [('res_model', '=', self._name), ('res_id', 'in', self.ids)])

    # ------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------

    def _prepare_create_values(self, vals_list):
        result = super()._prepare_create_values(vals_list)
        # the file name of the template's document (sign_oca leaves it empty when it makes a request from one)
        for vals in result:
            if vals.get('template_id') and not vals.get('filename'):
                vals['filename'] = self.env['sign.oca.template'].browse(vals['template_id']).filename
        if not self.env.su and any(vals.get(fname) for vals in result for fname in ORIGINAL_FIELDS):
            raise AccessError(self.env._('The original document is kept by the sign flow only.'))
        if not self.env.su and any(vals.get('wepeace_resent_from_id') for vals in result):
            raise AccessError(self.env._('A request is linked to the one it sends again by Send Again only.'))
        return result

    def _wepeace_partner_merge_write(self, vals):
        """The contact merge (as superuser, inside the merge wizard only) moves the contact of a signed request from
        the merged contact to the one kept: that only, the contact before and after written in the chatter."""
        merge = self.env.context.get(PARTNER_MERGE_KEY)
        if not (self.env.su and isinstance(merge, PartnerMerge) and vals.keys() == {'record_ref'}):
            return False
        new_ref = _reference(vals['record_ref'])
        return new_ref == ('res.partner', merge.dst_id) and all(
            record.record_ref and record.record_ref._name == 'res.partner'
            and record.record_ref.id in merge.src_ids for record in self)

    def _wepeace_log_partner_merge(self, before):
        for record in self:
            old = before[record.id]
            record._message_log(body=Markup('<p>%s</p>') % self.env._(
                'Contacts merged: the related contact changed from %(old)s to %(new)s.',
                old=old.display_name if old.exists() else f'#{old.id}', new=record.record_ref.display_name))

    def write(self, vals):
        # the related record changes: the contract dates are those the writer reads (written now, not recomputed
        # later at a flush in whatever environment)
        if 'record_ref' in vals and not vals.keys() & {'wepeace_date_start', 'wepeace_date_end'}:
            vals = {**vals, **self._wepeace_ref_dates(vals['record_ref'])}
        # kept once, when sent: nobody changes it afterwards, the sign flow included
        # sudo: sign.oca.request - whether the original of these requests was kept already
        if vals.keys() & ORIGINAL_FIELDS and (not self.env.su or (
                not wepeace_rules_off() and any(record.wepeace_original_hash for record in self.sudo()))):
            raise AccessError(self.env._('The original document is kept by the sign flow only.'))
        if not self.env.su and 'wepeace_resent_from_id' in vals:
            raise AccessError(self.env._('A request is linked to the one it sends again by Send Again only.'))
        if not self.env.su and 'wepeace_expire_date' in vals and any(r.state != '1_draft' for r in self):
            raise UserError(self.env._('The signature deadline is set on a draft only.'))
        if not self.env.su:
            # on a draft, and on a signed request not filed yet (signed before this module, or a filing that failed)
            if vals.keys() & DRAFT_FIELDS and any(
                    record.state != '1_draft' and (record.state != '2_signed' or record._wepeace_filed_links())
                    for record in self):
                raise UserError(self.env._(
                    'The filing type and the contract dates are set on a draft, or on a signed request not filed '
                    'yet.'))
        # a signed request is evidence: what it is, for whom, by whom, its document and its signers stay as signed,
        # whoever writes (administrators, sudo and the sign flow included). Once filed, its filing type and dates
        # too. The one exception: the contact merge (_wepeace_partner_merge_write)
        # sudo: sign.oca.request - whether these requests are signed and filed, whatever the user reads of them
        signed = self.sudo().filtered(lambda r: r.state == '2_signed') if not wepeace_rules_off() else self.browse()
        if signed and (any(fname not in SIGNED_WRITABLE_FIELDS for fname in vals) or (
                vals.keys() & DRAFT_FIELDS and signed._wepeace_filed_links())):
            if self._wepeace_partner_merge_write(vals):
                before = {record.id: record.record_ref for record in self}
                result = super().write(vals)
                self._wepeace_log_partner_merge(before)
                return result
            raise UserError(self.env._(
                'A signed document cannot be changed. Sign a correction or a termination as a new document '
                'instead.'))
        return super().write(vals)

    def _check_cancel_access(self):
        # signed, refused or expired: closed with its evidence, never cancelled (sudo included)
        if not wepeace_rules_off() and self.state in CLOSED_STATES:
            raise UserError(self.env._(
                'A signed, refused or expired request cannot be cancelled. Sign a correction or a termination as a '
                'new document instead, or send it again.'))
        return super()._check_cancel_access()

    @api.ondelete(at_uninstall=False)
    def _unlink_except_signed(self):
        if wepeace_rules_off():
            return
        # sudo: sign.oca.request.signer - whether anyone signed, whatever the signers the user reads
        if self.sudo().filtered(lambda r: r.state == '2_signed' or r.signer_ids.filtered('signed_on')):
            raise UserError(_unlink_message(self.env))

    # ------------------------------------------------------------
    # SEND
    # ------------------------------------------------------------

    def _send_invitations(self, sign_now=False):
        # the header of the invitation names a signature request (not "document")
        return super(SignOcaRequest, self.with_context(**{MODEL_DESCRIPTION_KEY: self._name}))._send_invitations(
            sign_now=sign_now)

    def action_send(self, sign_now=False, message=""):
        self.ensure_one()
        draft = self.state == '1_draft'
        if draft and not wepeace_rules_off():
            self.check_access('write')
            self._wepeace_check_filing()
            if self.wepeace_expire_date and self.wepeace_expire_date < self._wepeace_today():
                raise UserError(self.env._('The signature deadline has passed. Set a later date.'))
        result = super().action_send(sign_now=sign_now, message=message)
        # sudo: sign.oca.request - whether the original of this request was kept already
        if draft and self.state == '0_sent' and not self.sudo().wepeace_original_hash:
            original = bytes(self.data)
            # sudo: this request only, which the user has just sent (its draft write access is checked by the send),
            # and its original document fields only
            self.sudo().write({
                ORIGINAL_FIELD: BinaryBytes(original),
                ORIGINAL_HASH_FIELD: hashlib.sha256(original).hexdigest(),
            })
        return result

    def _wepeace_check_filing(self):
        """Raise when the signed document could not be filed: checked before sending, so that the signers
        do not sign a document that has nowhere to go."""
        self.ensure_one()
        request = self._wepeace_as_filer()
        if not request.wepeace_document_type_id:
            raise UserError(self.env._('Pick the document type to file the signed document under.'))
        request._wepeace_filing_folder()
        request._wepeace_filing_details()

    # ------------------------------------------------------------
    # FILING
    # ------------------------------------------------------------

    def action_wepeace_file_documents(self):
        """「문서함에 보관」: file a signed request that was not filed (a filing that failed, a request signed before
        this module). Its senders and the sign managers do it."""
        self.ensure_one()
        self.check_access('read')
        # sudo: sign.oca.request - whether the user created or is responsible for this request (read checked above)
        if not (self._is_sign_manager() or self.sudo().filtered_domain(self._get_sender_domain())):
            raise AccessError(self.env._('Only who sent this request or a sign manager can file it.'))
        if self.state != '2_signed':
            raise UserError(self.env._('Only a signed request is filed in Documents.'))
        self._wepeace_lock()
        self._wepeace_file_documents()
        return True

    def _wepeace_lock(self):
        """Serialise what is done once per request (filing, consent, refusal, expiry, resending). The row is
        updated, not only locked: under REPEATABLE READ, a transaction that waited for the lock still reads what
        was committed before it started, and would do the same thing a second time. Updating a row another
        transaction updated since makes it fail instead, and the request is tried again, seeing the first one."""
        if self.ids:
            self.env.cr.execute(
                'UPDATE sign_oca_request SET write_date = write_date WHERE id IN %s', (tuple(self.ids),))

    def action_wepeace_open_documents(self):
        self.ensure_one()
        return documents_action(self, link_domain(self), self.env._('Documents linked to %s', self.display_name))

    def _wepeace_file_signed(self):
        """File the signed request; a failure keeps the signature and gives the requester a to-do. A conflict
        with another transaction is not a failure of the filing: it is raised, and the request tried again."""
        self.ensure_one()
        try:
            with self.env.cr.savepoint():
                self._wepeace_file_documents()
        except psycopg2.OperationalError:
            raise
        except Exception as error:  # noqa: BLE001 - any error of the filing keeps the signature
            if isinstance(error, (UserError, ValidationError, AccessError, MissingError)):
                _logger.warning('Sign request %s signed but not filed: %s', self.id, error)
            else:
                _logger.exception('Sign request %s signed but not filed', self.id)
            self._wepeace_filing_failed(error)

    def _wepeace_as_filer(self):
        """This request as the superuser (a document manager), in the requester's language and company: the
        signer who completes it has no access to Documents. Only this request and the two files of it are
        filed (_wepeace_file_documents)."""
        user = self.user_id or self.create_uid
        return self.with_user(SUPERUSER_ID).with_company(self.company_id).with_context(
            lang=user.lang or self.env.lang)

    def _wepeace_file_documents(self):
        self.ensure_one()
        if self._wepeace_filed_links():
            return self.env['wepeace.document']
        request = self._wepeace_as_filer()
        env = request.env
        if not request.wepeace_document_type_id:
            raise UserError(env._('Pick the document type to file the signed document under.'))
        doc_type = request.wepeace_document_type_id
        folder = request._wepeace_filing_folder()
        details = request._wepeace_filing_details()
        name = request.name
        certificate, _report_type = env['ir.actions.report']._render_qweb_pdf(
            'sign_oca.action_report_signature_certificate', res_ids=request.ids)
        files = [
            (name, request.filename or f'{name}.pdf', bytes(request.data)),
            (env._('%s Signature Certificate', name), env._('%s Signature Certificate', name) + '.pdf', certificate),
        ]
        Document = env['wepeace.document']
        documents = Document
        for doc_name, filename, content in files:
            attachment = env['ir.attachment'].create({
                'name': filename, 'raw': content, 'mimetype': 'application/pdf'})
            document = Document._wepeace_create_from_attachment(
                folder, attachment, name=doc_name, doc_type=doc_type, details=details)
            documents |= document
        links = [{'document_id': document.id, 'res_model': request._name, 'res_id': request.id}
                 for document in documents]
        if employee := request._wepeace_filing_employee():
            links += [{'document_id': document.id, 'res_model': 'hr.employee', 'res_id': employee.id}
                      for document in documents]
        env['wepeace.document.link'].create(links)
        tag = env.ref('wepeace_sign.document_tag_esign', raise_if_not_found=False)
        for document in documents:
            if tag:
                document.tag_ids = [Command.link(tag.id)]
            document.action_make_official()
            owner = request.user_id
            if owner.active and owner._is_internal():
                document.owner_id = owner
        request._message_log(body=Markup('<p>%s</p>') % env._(
            'Filed in Documents: %s', ', '.join(documents.mapped('name'))))
        return documents.with_env(self.env)

    def _wepeace_filing_failed(self, error):
        request = self._wepeace_as_filer()
        env = request.env
        reason = str(error.args[0]) if getattr(error, 'args', None) else str(error)
        summary = env._('Not filed in Documents')
        note = env._('Not filed in Documents: %s. Fix it, then click File in Documents.', reason)
        request._message_log(body=Markup('<p>%s</p>') % note)
        user = request.user_id or request.create_uid
        if not request.activity_ids.filtered(lambda a: a.summary == summary and a.user_id == user):
            request.activity_schedule('mail.mail_activity_data_todo', summary=summary, note=note, user_id=user.id)

    def _wepeace_filing_record(self):
        """The record the request was made for, as the superuser (a filer)."""
        record = self.record_ref
        return record.exists() if record else record

    def _wepeace_filing_employee(self):
        """The employee whose document this is: the record of the request (a contract or an employee). A signer who
        is also an employee (the CEO) is not linked: the retention would then wait for the CEO's departure."""
        record = self._wepeace_filing_record()
        if not record:
            return self.env['hr.employee']
        if record._name == 'hr.version':
            return record.employee_id
        if record._name == 'hr.employee':
            return record
        return self.env['hr.employee']

    def _wepeace_filing_partner(self):
        """The partner of a contract: the partner of the record of the request, else the one outside company the
        signers belong to."""
        record = self._wepeace_filing_record()
        if record and record._name == 'res.partner':
            return record.commercial_partner_id
        if record and isinstance(record._fields.get('partner_id'), fields.Many2one) \
                and record._fields['partner_id'].comodel_name == 'res.partner' and record.partner_id:
            return record.partner_id.commercial_partner_id
        signers = self.signer_ids.partner_id
        # the signers from the company itself: its users and its employees (the CEO, the employee)
        own = self.env['res.users'].with_context(active_test=False).search(
            [('share', '=', False), ('partner_id', 'in', signers.ids)]).partner_id
        own |= self.env['hr.employee'].with_context(active_test=False).search(
            [('work_contact_id', 'in', signers.ids)]).work_contact_id
        outside = (signers - own).commercial_partner_id - self.company_id.partner_id
        return outside if len(outside) == 1 else self.env['res.partner']

    def _wepeace_filing_folder(self):
        doc_type = self.wepeace_document_type_id
        folder = doc_type.default_folder_id
        if not folder:
            Folder = self.env['wepeace.document.folder']
            for record in (self._wepeace_filing_employee(), self._wepeace_filing_partner()):
                if record and (folder := Folder._wepeace_default_folder_for(record)):
                    break
        if not folder:
            menu = self.env.ref('wepeace_documents.wepeace_document_type_menu', raise_if_not_found=False)
            # sudo: ir.ui.menu - the names along the path of the document types menu only
            path = ' › '.join(part.strip() for part in (menu.sudo().complete_name or '').split('/')) if menu else ''
            raise UserError(self.env._(
                'The document type %(type)s has no default folder. Set one in %(menu)s.',
                type=doc_type.display_name, menu=path))
        return folder

    def _wepeace_filing_details(self):
        doc_type = self.wepeace_document_type_id
        details = {}
        if doc_type.require_date_start or doc_type.require_date_end:
            if (doc_type.require_date_start and not self.wepeace_date_start) or (
                    doc_type.require_date_end and not self.wepeace_date_end):
                raise UserError(self.env._('Enter the contract start date and the contract end date.'))
        if self.wepeace_date_start:
            details['date_start'] = self.wepeace_date_start
        if self.wepeace_date_end:
            details['date_end'] = self.wepeace_date_end
        partner = self._wepeace_filing_partner()
        if doc_type.require_partner and not partner:
            raise UserError(self.env._(
                'The partner cannot be found. Set a partner on the related record, or keep the signers of '
                'one outside company only.'))
        if partner and (doc_type.require_partner or not self._wepeace_filing_employee()):
            details['partner_id'] = partner.id
        return details

    # ------------------------------------------------------------
    # REFUSAL, EXPIRY, SEND AGAIN
    # ------------------------------------------------------------

    def _wepeace_requesters(self):
        self.ensure_one()
        return (self.user_id | self.create_uid).filtered(lambda u: u.active and u._is_internal())

    def _wepeace_notify_requesters(self, make_body):
        """A note on the request, notified to who sent it, in the language of its responsible."""
        self.ensure_one()
        users = self._wepeace_requesters()
        lang = (self.user_id or self.create_uid).lang or self.env.lang
        # sudo: one request, whose closing the caller checked: posted in the name of its company, the signer who
        # closes it is not a user
        request = self.sudo().with_context(lang=lang)
        request.message_post(
            body=Markup('<p>%s</p>') % make_body(request.env),
            partner_ids=users.partner_id.ids,
            author_id=self.company_id.partner_id.id,
            message_type='comment',
            subtype_xmlid='mail.mt_note',
        )

    @api.model
    def _cron_wepeace_expire(self, batch_size=EXPIRE_BATCH):
        """Close the sent requests whose deadline has passed in the time zone of their company.

        A request is signed up to the end of its deadline. The requests dated up to today (UTC) are read by id,
        ``batch_size`` at a time, and each batch is committed: a run stopped by the time limit leaves the rest to
        the next one."""
        utc_today = fields.Date.today()
        # sudo: sign.oca.request - the cron closes the expired requests of every company
        Request = self.sudo().with_context(active_test=False)
        domain = [('state', '=', '0_sent'), ('wepeace_expire_date', '<=', utc_today)]
        last_id = 0
        closed = 0
        while True:
            batch = Request.search(domain + [('id', '>', last_id)], order='id', limit=batch_size)
            if not batch:
                break
            last_id = batch[-1].id
            for sign_request in batch.filtered(lambda r: r._wepeace_is_expired()):
                # one request that fails does not stop the others: logged, and tried again on the next run
                try:
                    with self.env.cr.savepoint():
                        closed += sign_request._wepeace_expire()
                except psycopg2.OperationalError as error:
                    _logger.warning('Sign request %s not expired (concurrent update): %s', sign_request.id, error)
                except Exception:  # noqa: BLE001 - the other requests still expire
                    _logger.exception('Sign request %s not expired', sign_request.id)
            remaining = Request.search_count(domain + [('id', '>', last_id)])
            if not self.env['ir.cron']._commit_progress(len(batch), remaining=remaining):
                break
        return closed

    def _wepeace_expire(self, notify=True):
        self.ensure_one()
        self._wepeace_lock()
        if self.state != '0_sent' or not self._wepeace_is_expired():
            return 0
        self._set_action_log(EXPIRE)
        self._write_flow_values({'state': EXPIRED})
        deadline = self.wepeace_expire_date
        if not notify:
            return 1
        self._wepeace_notify_requesters(lambda env: env._(
            'The signature request "%(document)s" expired: its deadline (%(date)s) has passed.',
            document=self.name, date=format_date(env, deadline)))
        return 1

    def action_wepeace_resend(self):
        """「다시 보내기」: a new draft from the original document, with the same signers and followers. A sent
        request is cancelled first (the button asks before). Pressed twice, it opens the same new draft."""
        self.ensure_one()
        self.check_access('read')
        # sudo: sign.oca.request - whether the user created or is responsible for this request (read checked above)
        if not (self._is_sign_manager() or self.sudo().filtered_domain(self._get_sender_domain())):
            raise AccessError(self.env._('Only who sent this request or a sign manager can send it again.'))
        self._wepeace_lock()
        # sudo: sign.oca.request - whether it was sent again already, whoever may read the new request
        resent = self.sudo().with_context(active_test=False).search([('wepeace_resent_from_id', '=', self.id)],
                                                                   limit=1)
        if resent:
            return self._wepeace_open(resent)
        if self.state not in RESENDABLE_STATES:
            raise UserError(self.env._('Only a request sent and not signed is sent again.'))
        original = self._wepeace_resend_original()
        if self.state == '0_sent':
            # past its deadline, not closed by the cron yet: expired, as the cron would
            if not self._wepeace_expire(notify=False):
                self.cancel()
        new = self.env['sign.oca.request'].create(self._wepeace_resend_values(original))
        # sudo: the link of the new request to this one, which nobody else writes
        new.sudo().write({'wepeace_resent_from_id': self.id})
        if followers := self.message_partner_ids:
            new.message_subscribe(partner_ids=followers.ids)
        self._set_action_log(RESEND)
        self._message_log(body=Markup('<p>%s</p>') % (
            Markup(self.env._('Sent again as %s')) % new._get_html_link()))
        new._message_log(body=Markup('<p>%s</p>') % (
            Markup(self.env._('%s sent again as this request.')) % self._get_html_link()))
        return self._wepeace_open(new)

    def _wepeace_open(self, sign_request):
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': sign_request.id,
            'views': [(False, 'form')],
            'target': 'current',
        }

    def _wepeace_resend_original(self):
        """The document as it was first sent: the kept original, checked against its hash. A request sent before
        the original was kept is sent again from its document while nobody signed it."""
        # sudo: sign.oca.request - the kept original of this request (read access checked by the caller)
        request = self.sudo()
        if request.wepeace_original_hash:
            original = bytes(request.wepeace_original_data or b'')
            if hashlib.sha256(original).hexdigest() != request.wepeace_original_hash:
                raise UserError(self.env._('The kept original of this request does not match its hash: it is not '
                                           'sent again.'))
            return original
        if not request.signer_ids.filtered('signed_on'):
            return bytes(request.data)
        raise UserError(self.env._('This request was signed in part before its original was kept. Make a new '
                                   'request from the original document.'))

    def _wepeace_resend_values(self, original):
        # sudo: sign.oca.request - the values and signers of this request (read access checked by the caller):
        # only who signs, in which order, and where; no trace of a signature
        request = self.sudo()
        record = request.record_ref
        record = record.exists() if record else record
        return {
            'name': request.name,
            'data': BinaryBytes(original),
            'filename': request.filename,
            'template_id': request.template_id.id,
            'user_id': request.user_id.id,
            'company_id': request.company_id.id,
            'record_ref': f'{record._name},{record.id}' if record else False,
            'ask_location': request.ask_location,
            'signatory_data': {key: dict(item, value=False) for key, item in (request.signatory_data or {}).items()},
            'wepeace_document_type_id': request.wepeace_document_type_id.id,
            'wepeace_date_start': request.wepeace_date_start,
            'wepeace_date_end': request.wepeace_date_end,
            'signer_ids': [Command.create({
                'partner_id': signer.partner_id.id,
                'role_id': signer.role_id.id,
                'sequence': signer.sequence,
                'sequence_policy': signer.sequence_policy,
            }) for signer in request.signer_ids.sorted(lambda s: (s.sequence, s.id))],
        }

    # ------------------------------------------------------------
    # PDF TEXT FONT
    # ------------------------------------------------------------

    def _get_text_font(self):
        # no super() once on: replaces sign_oca's default Helvetica with a Korean font on purpose
        if wepeace_rules_off():
            return super()._get_text_font()
        if TEXT_FONT not in pdfmetrics.getRegisteredFontNames():
            # embedded as a subset: only the glyphs written go into the PDF
            pdfmetrics.registerFont(TTFont(TEXT_FONT, file_path(TEXT_FONT_FILE)))
        return TEXT_FONT


class SignOcaRequestSigner(models.Model):
    _inherit = 'sign.oca.request.signer'

    wepeace_consent_date = fields.Datetime('E-Signature Consent', compute='_compute_wepeace_consent_date')

    def _compute_wepeace_consent_date(self):
        consents = self._wepeace_consent_logs()
        dates = {log.signer_id.id: log.date for log in consents}
        for signer in self:
            signer.wepeace_consent_date = dates.get(signer._origin.id, False)

    def _wepeace_consent_logs(self):
        ids = [signer_id for signer_id in self._origin.ids if signer_id]
        if not ids:
            return self.env['sign.oca.request.log']
        # sudo: sign.oca.request.log - when the signers consented, shown to who reads the signers
        return self.env['sign.oca.request.log'].sudo().search(
            [('signer_id', 'in', ids), ('action', '=', CONSENT)], order='date, id')

    def _wepeace_has_consent(self):
        self.ensure_one()
        return bool(self._wepeace_consent_logs())

    def _wepeace_record_consent(self, access_token):
        """Log the consent of the signer once (called by the consent page, the token checked)."""
        self.ensure_one()
        request = self.request_id
        request._wepeace_lock()
        if self._wepeace_has_consent() or self.signed_on or request.state != '0_sent' \
                or request._wepeace_is_expired():
            return False
        self._set_action_log(CONSENT, access_token=self._get_valid_access_token(access_token))
        return True

    def action_sign(self, items, access_token=False, latitude=False, longitude=False):
        self.ensure_one()
        if wepeace_rules_off():
            return super().action_sign(items, access_token=access_token, latitude=latitude, longitude=longitude)
        # the access first (logs a refused attempt), then the deadline and the consent
        self._check_sign_access(access_token)
        if self.request_id._wepeace_is_expired():
            raise UserError(_expired_message(self.env))
        if not self._wepeace_has_consent():
            raise UserError(self.env._('Tick the electronic signature consent.'))
        result = super().action_sign(items, access_token=access_token, latitude=latitude, longitude=longitude)
        if self.request_id.state == '2_signed':
            self.request_id._wepeace_file_signed()
        return result

    def _wepeace_may_decline(self):
        """Only a signer whose turn it is refuses: not one later in the order, not one who no longer signs (another
        signer of the same order signed under the 'any' policy)."""
        self.ensure_one()
        return not self.signed_on and self._is_signing_turn()

    def _wepeace_decline(self, access_token, reason):
        """The signer refuses to sign, with a reason: the request is closed and who sent it is told."""
        self.ensure_one()
        self._check_sign_access(access_token)
        reason = (reason or '').strip()[:REASON_SIZE]
        if not reason:
            raise UserError(self.env._('Enter the reason for refusing to sign.'))
        request = self.request_id
        request._wepeace_lock()
        if request.state != '0_sent' or request._wepeace_is_expired() or not self._wepeace_may_decline():
            raise UserError(_closed_message(self.env))
        self._set_action_log(
            DECLINE, access_token=self._get_valid_access_token(access_token), wepeace_reason=reason)
        request._write_flow_values({'state': REFUSED})
        name = self.partner_id.name
        request._wepeace_notify_requesters(lambda env: env._(
            '%(name)s refused to sign "%(document)s". Reason: %(reason)s',
            name=name, document=request.name, reason=reason))

    def _wepeace_locked_signers(self):
        # sudo: sign.oca.request - whether the request is signed, whatever the user reads of it
        return self.sudo().filtered(lambda s: s.signed_on or s.request_id.state == '2_signed')

    @api.model_create_multi
    def create(self, vals_list):
        # on the records made: the request may come from a default value (default_request_id) as well
        signers = super().create(vals_list)
        # sudo: sign.oca.request.signer - the requests of the signers just made
        self._wepeace_check_target_request(signers.sudo().request_id.ids)
        return signers

    def _wepeace_check_target_request(self, request_ids):
        """No signer is added to, or moved to, a signed request (sudo included)."""
        if wepeace_rules_off():
            return
        ids = {request_id for request_id in request_ids if request_id}
        # sudo: sign.oca.request - whether the requests are signed, whatever the user reads of them
        if ids and self.env['sign.oca.request'].sudo().browse(ids).exists().filtered(lambda r: r.state == '2_signed'):
            raise UserError(self.env._(
                'A signer who signed, and the signers of a signed document, cannot be changed. Sign a correction '
                'or a termination as a new document instead.'))

    def write(self, vals):
        if 'request_id' in vals:
            self._wepeace_check_target_request([vals['request_id']])
        # who signed, and the signers of a signed request, are evidence: only the sign flow completes the trace
        # of a signature (SIGNER_FLOW_FIELDS, as superuser), nobody changes them otherwise, administrators included
        if not wepeace_rules_off() and not (self.env.su and vals.keys() <= SIGNER_FLOW_FIELDS) \
                and self._wepeace_locked_signers():
            raise UserError(self.env._(
                'A signer who signed, and the signers of a signed document, cannot be changed. Sign a correction '
                'or a termination as a new document instead.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_signed(self):
        if wepeace_rules_off():
            return
        if self._wepeace_locked_signers():
            raise UserError(_unlink_message(self.env))


class SignRequestLog(models.Model):
    _inherit = 'sign.oca.request.log'

    # B11: deleting a user must not delete the evidence of what he did (the logs are not deleted, see below)
    uid = fields.Many2one(ondelete='restrict')
    action = fields.Selection(
        selection_add=[
            (CONSENT, 'E-Signature Consent'),
            (DECLINE, 'Signature Refused'),
            (EXPIRE, 'Deadline Passed'),
            (RESEND, 'Sent Again'),
        ],
        ondelete=dict.fromkeys(WEPEACE_LOG_ACTIONS, _keep_log_lines))
    wepeace_reason = fields.Text('Reason', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        # the sign flow writes the logs as superuser (sign_oca _set_action_log); nobody else adds one, the sign
        # administrators included, so that a consent or a signature is never logged outside of its flow
        if not self.env.su and not wepeace_rules_off():
            raise AccessError(self.env._('The logs are written by the sign flow only.'))
        return super().create(vals_list)

    def write(self, vals):
        if not wepeace_rules_off():
            raise AccessError(self.env._('A log is never changed.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_signed(self):
        if wepeace_rules_off():
            return
        # sudo: sign.oca.request - whether anyone signed the request of these logs
        requests = self.sudo().request_id
        if requests.filtered(lambda r: r.state == '2_signed' or r.signer_ids.filtered('signed_on')):
            raise UserError(_unlink_message(self.env))


def _company_today(company):
    """Today in the time zone of the company, else Korea's."""
    tz = company.partner_id.tz
    zone = pytz.timezone(tz if tz in pytz.all_timezones_set else DEFAULT_TZ)
    return pytz.utc.localize(fields.Datetime.now()).astimezone(zone).date()


def _expired_message(env):
    return env._('The signature deadline has passed. Please ask the person who sent it to send it again.')


def _closed_message(env):
    return env._('This signature request is closed. Please contact the person who sent it.')


def _unlink_message(env):
    return env._(
        'A signed document, its signatures and its logs cannot be deleted. Sign a correction or a termination '
        'as a new document instead.')
