import base64
import hashlib
import json
import logging
import re
from datetime import timedelta
from unittest.mock import patch

import psycopg2.errors
from reportlab.pdfbase.ttfonts import TTFont

from freezegun import freeze_time

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tools import file_path, format_date, misc, mute_logger

from odoo.addons.sign_oca.tests.common import SignOcaSeatMixin
from odoo.addons.wepeace_sign.models.sign_oca_request import TEXT_FONT_FILE

_logger = logging.getLogger(__name__)

# Hangul, Hanja, circled numbers and the reference mark of a Korean contract
KOREAN_TEXT = '홍길동 計約 ①② ※'
# the CSRF token of a page: a form field, or the session value of the portal layout
CSRF = re.compile(r'csrf_token(?:" value="|\W{1,4})([0-9a-f]{40}o[0-9a-f]+)')


@tagged('post_install', '-at_install')
class TestWepeaceSign(SignOcaSeatMixin, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with misc.file_open('sign_oca/tests/empty.pdf', 'rb') as pdf:
            cls.pdf = pdf.read()
        cls.data = base64.b64encode(cls.pdf).decode()
        cls.company_partner = cls.env.company.partner_id
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        sign_user = cls.env.ref('sign_oca.sign_oca_group_user')
        doc_user = cls.env.ref('wepeace_documents.group_documents_user')
        cls.hr_user = Users.create({
            'name': 'HR officer', 'login': 'wp_sign_hr', 'password': 'wp_sign_hr', 'email': 'hr@example.com',
            'group_ids': [Command.set((sign_user | doc_user | cls.env.ref('hr.group_hr_user')).ids)]})
        cls.user_a = Users.create({
            'name': 'Employee A', 'login': 'wp_sign_a', 'password': 'wp_sign_a',
            'group_ids': [Command.set((cls.env.ref('base.group_user') | doc_user).ids)]})
        cls.user_b = Users.create({
            'name': 'Employee B', 'login': 'wp_sign_b', 'password': 'wp_sign_b',
            'group_ids': [Command.set((sign_user | doc_user).ids)]})
        cls.user_ceo = Users.create({
            'name': 'CEO', 'login': 'wp_sign_ceo', 'password': 'wp_sign_ceo',
            'group_ids': [Command.set((cls.env.ref('base.group_user') | doc_user).ids)]})
        Employee = cls.env['hr.employee']
        cls.employee_a = Employee.create({'name': 'Employee A', 'user_id': cls.user_a.id})
        cls.employee_b = Employee.create({'name': 'Employee B', 'user_id': cls.user_b.id})
        cls.employee_ceo = Employee.create({'name': 'CEO', 'user_id': cls.user_ceo.id})
        # gate G1: the contacts of the employees hang under the company
        (cls.user_a | cls.user_b | cls.user_ceo).partner_id.parent_id = cls.company_partner
        cls.role_employee = cls.env.ref('sign_oca.sign_role_customer')
        cls.role_company = cls.env['sign.oca.role'].create({'name': 'Company', 'partner_selection_policy': 'empty'})
        Folder = cls.env['wepeace.document.folder']
        cls.folder_labor = Folder.create({'name': 'Labor files'})
        cls.folder_contract = Folder.create({'name': 'Contract files'})
        cls.type_labor = cls.env.ref('wepeace_documents.document_type_labor')
        cls.type_contract = cls.env.ref('wepeace_documents.document_type_contract')
        cls.type_labor.default_folder_id = cls.folder_labor
        cls.type_contract.default_folder_id = cls.folder_contract
        cls.customer = cls.env['res.partner'].create({'name': 'Customer Co', 'is_company': True})
        cls.customer_contact = cls.env['res.partner'].create(
            {'name': 'Customer signer', 'parent_id': cls.customer.id, 'email': 'c@example.com'})

    # ---------------------------------------------------------------- helpers

    def _request(self, signers, record=None, doc_type=None, **vals):
        """A draft: [(partner, role, sequence)], one text field per role."""
        sign_request = self.env['sign.oca.request'].create({
            'data': self.data,
            'name': 'Employment contract',
            'user_id': self.hr_user.id,
            'record_ref': f'{record._name},{record.id}' if record else False,
            'wepeace_document_type_id': (doc_type or self.type_labor).id,
            'signer_ids': [Command.create({'partner_id': partner.id, 'role_id': role.id, 'sequence': sequence})
                           for partner, role, sequence in signers],
            **vals,
        })
        for _partner, role, _sequence in signers:
            sign_request.add_item({
                'field_id': self.env.ref('sign_oca.sign_field_name').id, 'role_id': role.id, 'page': 1,
                'position_x': 10, 'position_y': 10, 'width': 40, 'height': 5, 'required': True})
        return sign_request

    def _labor_request(self):
        return self._request([
            (self.user_a.partner_id, self.role_employee, 10),
            (self.user_ceo.partner_id, self.role_company, 20),
        ], record=self.employee_a)

    def _items(self, signer, value='My Name'):
        return {key: dict(val, value=value) for key, val in signer.sudo().get_info()['items'].items()}

    def _consent(self, signer):
        signer.sudo()._wepeace_record_consent(signer.sudo().access_token)

    def _sign(self, signer, value='My Name', consent=True):
        if consent:
            self._consent(signer)
        signer = signer.sudo()
        return signer.action_sign(self._items(signer, value), access_token=signer.access_token)

    def _sign_all(self, sign_request):
        for signer in sign_request.signer_ids.sorted('sequence'):
            self._sign(signer)

    def _filed(self, sign_request):
        links = self.env['wepeace.document.link'].search(
            [('res_model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id)])
        return links.document_id

    def _logs(self, sign_request, action):
        return self.env['sign.oca.request.log'].search(
            [('request_id', '=', sign_request.id), ('action', '=', action)])

    # ---------------------------------------------------------------- gates

    def test_gate_employee_partner_under_company(self):
        """G1: with the contacts under the company, B reads nothing of A's contract; A signs it."""
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign(sign_request.signer_ids.filtered(lambda s: s.partner_id == self.user_a.partner_id))
        env_b = self.env(user=self.user_b)
        self.assertFalse(env_b['sign.oca.request'].search([('id', '=', sign_request.id)]))
        self.assertFalse(env_b['sign.oca.request'].search_count([]))
        self.assertFalse(env_b['sign.oca.request.signer'].search([('request_id', '=', sign_request.id)]))
        self.assertFalse(env_b['sign.oca.request.log'].search([('request_id', '=', sign_request.id)]))
        self.assertFalse(env_b['sign.oca.request']._read_group([], aggregates=['__count'])[0][0])
        with self.assertRaises((AccessError, UserError)):
            sign_request.with_user(self.user_b).export_data(['name'])
        self.assertFalse(env_b['res.users'].sign_oca_request_user_count())
        # the CEO, under the same company, sees his turn and his button
        as_ceo = sign_request.with_user(self.user_ceo)
        self.assertTrue(as_ceo.to_sign)
        self.assertEqual(as_ceo.signer_id.partner_id, self.user_ceo.partner_id)
        # portal: B's list and the download of A's document
        self.authenticate('wp_sign_b', 'wp_sign_b')
        page = self.url_open('/my/sign_requests')
        self.assertNotIn('Employment contract', page.text)
        self.assertEqual(self.url_open(f'/my/sign/{sign_request.id}/download').status_code, 404)

    def test_gate_document_not_visible_to_other_employee(self):
        """G2: the filed documents are read by the employee they are about and the document managers only."""
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        documents = self._filed(sign_request)
        self.assertEqual(len(documents), 2)
        Document = self.env['wepeace.document']
        self.assertFalse(Document.with_user(self.user_b).search([('id', 'in', documents.ids)]))
        self.assertFalse(self.env['wepeace.document.version'].with_user(self.user_b).search(
            [('document_id', 'in', documents.ids)]))
        self.assertEqual(Document.with_user(self.user_a).search([('id', 'in', documents.ids)]), documents)
        # the CEO signed but is not linked: he does not read them either
        self.assertFalse(Document.with_user(self.user_ceo).search([('id', 'in', documents.ids)]))
        # a folder line opening the folder to everyone opens them to everyone (the manual warns about it)
        self.env['wepeace.document.access'].create(
            {'folder_id': self.folder_labor.id, 'scope': 'everyone', 'level': 'view'})
        self.assertEqual(Document.with_user(self.user_b).search([('id', 'in', documents.ids)]), documents)

    def test_gate_signed_pdf_not_in_public_chatter(self):
        """G3: the signed PDF goes to the signers only, not to the followers nor to other employees."""
        self.env.company.sign_oca_send_sign_request_copy = True
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        attachment = self.env['ir.attachment'].search([
            ('res_model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id), ('res_field', '=', 'data')])
        messages = self.env['mail.message'].search([('attachment_ids', 'in', attachment.ids)])
        self.assertTrue(messages)
        self.assertLessEqual(messages.partner_ids, sign_request.signer_ids.partner_id)
        self.assertFalse(messages.filtered(lambda m: m.model == 'sign.oca.request'))
        self.assertFalse(self.env['mail.message'].with_user(self.user_b).search(
            [('model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id)]))

    # ---------------------------------------------------------------- filing

    def test_file_labor_on_complete(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        self.assertEqual(sign_request.state, '2_signed')
        documents = self._filed(sign_request)
        self.assertEqual(len(documents), 2)
        tag = self.env.ref('wepeace_sign.document_tag_esign')
        for document in documents:
            self.assertEqual(document.type_id, self.type_labor)
            self.assertEqual(document.folder_id, self.folder_labor)
            self.assertEqual(document.state, 'official')
            self.assertEqual(document.owner_id, self.hr_user)
            self.assertIn(tag, document.tag_ids)
            links = document.link_ids
            self.assertEqual(set(links.mapped('res_model')), {'sign.oca.request', 'hr.employee'})
            self.assertEqual(links.filtered(lambda link: link.res_model == 'hr.employee').res_id,
                             self.employee_a.id)
            # still employed: retention without an end
            self.assertFalse(document.retention_until)
        signed = documents.filtered(lambda d: d.name == sign_request.name)
        certificate = documents - signed
        self.assertEqual(signed.official_version_id.checksum, sign_request.current_hash)
        self.assertEqual(bytes(signed.official_version_id.attachment_id.raw), bytes(sign_request.data))
        self.assertIn(sign_request.name, certificate.name)
        self.assertEqual(sign_request.with_user(self.hr_user).wepeace_document_count, 2)
        self.assertTrue(sign_request.wepeace_is_filed)

    def test_ceo_signer_not_linked(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        employees = self._filed(sign_request).link_ids.filtered(lambda link: link.res_model == 'hr.employee')
        self.assertEqual(set(employees.mapped('res_id')), {self.employee_a.id})

    def test_file_contract_details(self):
        sign_request = self._request([
            (self.customer_contact, self.role_employee, 10),
            (self.user_ceo.partner_id, self.role_company, 20),
        ], doc_type=self.type_contract, wepeace_date_start='2027-01-01', wepeace_date_end='2027-12-31')
        sign_request.action_send()
        self._sign_all(sign_request)
        documents = self._filed(sign_request)
        self.assertEqual(len(documents), 2)
        for document in documents:
            self.assertEqual(document.partner_id, self.customer)
            self.assertEqual(str(document.date_start), '2027-01-01')
            self.assertEqual(str(document.date_end), '2027-12-31')
            self.assertEqual(str(document.retention_until)[:4], '2037')
            self.assertFalse(document.link_ids.filtered(lambda link: link.res_model == 'hr.employee'))

    def test_contract_dates_from_hr_version(self):
        version = self.employee_a.version_id
        version.write({'contract_date_start': '2027-03-01', 'contract_date_end': '2028-02-28'})
        sign_request = self._request([(self.user_a.partner_id, self.role_employee, 10)], record=version)
        self.assertEqual(str(sign_request.wepeace_date_start), '2027-03-01')
        self.assertEqual(str(sign_request.wepeace_date_end), '2028-02-28')
        sign_request.action_send()
        self._sign_all(sign_request)
        links = self._filed(sign_request).link_ids.filtered(lambda link: link.res_model == 'hr.employee')
        self.assertEqual(set(links.mapped('res_id')), {self.employee_a.id})

    def test_template_gives_type(self):
        template = self.env['sign.oca.template'].create(
            {'name': 'Contract template', 'data': self.data, 'wepeace_document_type_id': self.type_contract.id})
        sign_request = self.env['sign.oca.request'].create(
            {'name': 'From template', 'data': self.data, 'template_id': template.id})
        self.assertEqual(sign_request.wepeace_document_type_id, self.type_contract)

    def test_send_checks(self):
        sign_request = self._labor_request()
        sign_request.wepeace_document_type_id = False
        with self.assertRaises(UserError):
            sign_request.action_send()
        self.assertEqual(sign_request.state, '1_draft')
        sign_request.wepeace_document_type_id = self.type_labor
        self.type_labor.default_folder_id = False
        with self.assertRaises(UserError):
            sign_request.action_send()
        self.type_labor.default_folder_id = self.folder_labor
        contract = self._request([(self.customer_contact, self.role_employee, 10)], doc_type=self.type_contract)
        with self.assertRaises(UserError):
            contract.action_send()
        # two outside companies: the partner of the contract cannot be told
        other = self.env['res.partner'].create({'name': 'Other Co', 'is_company': True})
        two = self._request([
            (self.customer_contact, self.role_employee, 10),
            (other, self.role_company, 20),
        ], doc_type=self.type_contract, wepeace_date_start='2027-01-01', wepeace_date_end='2027-12-31')
        with self.assertRaises(UserError):
            two.action_send()
        sign_request.action_send()
        self.assertEqual(sign_request.state, '0_sent')
        # set on a draft only
        with self.assertRaises(UserError):
            sign_request.with_user(self.hr_user).write({'wepeace_document_type_id': self.type_contract.id})

    def test_document_checksum_equals_request_hash(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        signed = self._filed(sign_request).filtered(lambda d: d.name == sign_request.name)
        self.assertEqual(signed.official_version_id.checksum, hashlib.sha1(bytes(sign_request.data)).hexdigest())

    def test_certificate_filed_with_consent(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        certificate = self._filed(sign_request).filtered(lambda d: d.name != sign_request.name)
        content = bytes(certificate.official_version_id.attachment_id.raw).decode()
        consent = self._logs(sign_request, 'wepeace_consent')
        self.assertEqual(len(consent), 2)
        env = self.env(context={'lang': self.hr_user.lang})
        label = dict(env['sign.oca.request.log']._fields['action']._description_selection(env))
        self.assertIn(label['wepeace_consent'], content)

    def test_filing_failure_does_not_block_signature(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        RequestModel = type(self.env['sign.oca.request'])
        original = RequestModel._wepeace_file_documents

        def fail(record):
            raise UserError('folder archived')
        with patch.object(RequestModel, '_wepeace_file_documents', fail), mute_logger(
                'odoo.addons.wepeace_sign.models.sign_oca_request'):
            self._sign_all(sign_request)
        self.assertEqual(sign_request.state, '2_signed')
        self.assertFalse(self._filed(sign_request))
        activity = sign_request.activity_ids
        self.assertEqual(len(activity), 1)
        self.assertEqual(activity.user_id, self.hr_user)
        self.assertFalse(sign_request.wepeace_is_filed)
        self.assertTrue(original)
        # the button files it, once
        sign_request.with_user(self.hr_user).action_wepeace_file_documents()
        sign_request.with_user(self.hr_user).action_wepeace_file_documents()
        self.assertEqual(len(self._filed(sign_request)), 2)
        # someone who did not send it does not file it
        with self.assertRaises(AccessError):
            sign_request.with_user(self.user_b).action_wepeace_file_documents()

    def test_filing_idempotent(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        sign_request._wepeace_file_documents()
        sign_request._wepeace_file_signed()
        self.assertEqual(len(self._filed(sign_request)), 2)

    def test_original_pdf_kept(self):
        sign_request = self._labor_request()
        self.assertFalse(sign_request.wepeace_original_data)
        sign_request.action_send()
        self.assertEqual(bytes(sign_request.wepeace_original_data), self.pdf)
        self._sign_all(sign_request)
        self.assertNotEqual(bytes(sign_request.data), self.pdf)
        self.assertEqual(bytes(sign_request.wepeace_original_data), self.pdf)
        with self.assertRaises(AccessError):
            sign_request.with_user(self.hr_user).write({'wepeace_original_data': self.data})
        with self.assertRaises(AccessError):
            self.env['sign.oca.request'].with_user(self.hr_user).create(
                {'name': 'x', 'data': self.data, 'wepeace_original_data': self.data})

    # ---------------------------------------------------------------- consent

    def test_sign_refused_without_consent(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        with self.assertRaises(UserError):
            self._sign(signer, consent=False)
        self.assertFalse(signer.signed_on)
        # the sign page itself shows the consent page first
        page = self.url_open(signer.sudo().access_url)
        self.assertEqual(page.status_code, 200)
        self.assertIn(f'/wepeace_sign/consent/{signer.id}/', page.text)
        self.assertNotIn('initDocumentToSign', page.text)
        # and the JSON sign route refuses
        response = self.url_open(
            f'/sign_oca/sign/{signer.id}/{signer.sudo().access_token}',
            data=json.dumps({'params': {'items': self._items(signer)}}),
            headers={'Content-Type': 'application/json'})
        self.assertIn('error', response.json())
        self.env.invalidate_all()
        self.assertFalse(signer.signed_on)

    def test_consent_logged_once(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        token = signer.sudo().access_token
        page = self.url_open(signer.sudo().access_url)
        csrf = CSRF.search(page.text).group(1)
        url = f'/wepeace_sign/consent/{signer.id}/{token}'
        # not ticked: the page again, with the message
        response = self.url_open(url, data={'csrf_token': csrf})
        self.assertIn('alert-danger', response.text)
        self.assertFalse(self._logs(sign_request, 'wepeace_consent'))
        # without the CSRF token: refused
        self.assertEqual(self.url_open(url, data={'consent': '1'}).status_code, 400)
        for _attempt in range(2):
            response = self.url_open(url, data={'consent': '1', 'csrf_token': csrf},
                                     headers={'User-Agent': 'ConsentTest/1.0'})
            self.assertEqual(response.status_code, 200)
        self.assertIn('initDocumentToSign', response.text)
        consent = self._logs(sign_request, 'wepeace_consent')
        self.assertEqual(len(consent), 1)
        self.assertEqual(consent.partner_id, self.user_a.partner_id)
        self.assertEqual(consent.user_agent, 'ConsentTest/1.0')
        self.assertTrue(consent.ip)
        self.assertTrue(signer.wepeace_consent_date)
        # a wrong token: nothing
        self.url_open(f'/wepeace_sign/consent/{signer.id}/wrong-token', data={'consent': '1', 'csrf_token': csrf})
        self.assertEqual(len(self._logs(sign_request, 'wepeace_consent')), 1)

    def test_consent_refused_to_another_logged_user(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        self.authenticate('wp_sign_b', 'wp_sign_b')
        page = self.url_open(signer.sudo().access_url)
        self.assertEqual(page.status_code, 403)
        csrf = CSRF.search(self.url_open('/my').text).group(1)
        self.url_open(f'/wepeace_sign/consent/{signer.id}/{signer.sudo().access_token}',
                      data={'consent': '1', 'csrf_token': csrf})
        self.assertFalse(self._logs(sign_request, 'wepeace_consent'))

    def test_closed_request_page(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        sign_request.cancel()
        page = self.url_open(signer.sudo().access_url)
        self.assertIn('o_wepeace_sign_page', page.text)
        self.assertNotIn('/wepeace_sign/consent/', page.text)

    def test_source_link(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        self.assertNotIn('AGPL-3', self.url_open(signer.sudo().access_url).text)
        self.env['ir.config_parameter'].set_str('wepeace_sign.source_url', 'https://example.com/sign-source')
        page = self.url_open(signer.sudo().access_url)
        self.assertIn('href="https://example.com/sign-source"', page.text)

    # ---------------------------------------------------------------- deletion

    def test_unlink_signed_refused(self):
        draft = self._labor_request()
        draft_logs = self._logs(draft, 'create')
        draft_logs.unlink()
        draft.signer_ids[:1].unlink()
        draft.unlink()
        sign_request = self._labor_request()
        sign_request.action_send()
        first = sign_request.signer_ids.sorted('sequence')[0]
        self._sign(first)
        # partly signed: kept already
        with self.assertRaises(UserError):
            sign_request.unlink()
        self._sign(sign_request.signer_ids.sorted('sequence')[1])
        for records in (sign_request, sign_request.signer_ids, sign_request.signer_ids[1],
                        self._logs(sign_request, 'sign'), self._logs(sign_request, 'view')):
            with self.assertRaises(UserError):
                records.sudo().unlink()
        # the user of a log is not deleted with it
        log_user = self._logs(sign_request, 'create').uid
        self.assertEqual(log_user._fields['id'].type, 'integer')
        self.assertEqual(self.env['sign.oca.request.log']._fields['uid'].ondelete, 'restrict')

    # ---------------------------------------------------------------- evidence (B1 review M1~M3, S2, S3)

    def _sign_admin(self):
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Sign admin', 'login': 'wp_sign_admin', 'password': 'wp_sign_admin',
            'group_ids': [Command.set((self.env.ref('base.group_user')
                                       | self.env.ref('sign_oca.sign_oca_group_admin')).ids)]})

    def test_logs_not_rewritten(self):
        """M1 ①: a log is never changed, and the logs are written by the sign flow only (the consent too)."""
        admin = self._sign_admin()
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = sign_request.signer_ids.sorted('sequence')[0]
        self._consent(signer)
        consent = self._logs(sign_request, 'wepeace_consent')
        for log in (consent, self._logs(sign_request, 'create')):
            with self.assertRaises((AccessError, UserError)):
                log.with_user(admin).write({'ip': '10.0.0.1', 'date': '2020-01-01 00:00:00'})
            with self.assertRaises((AccessError, UserError)):
                log.sudo().write({'action': 'view'})
        with self.assertRaises(AccessError):
            self.env['sign.oca.request.log'].with_user(admin).create({
                'request_id': sign_request.id, 'signer_id': signer.id, 'action': 'wepeace_consent',
                'partner_id': signer.partner_id.id})
        self.assertEqual(len(self._logs(sign_request, 'wepeace_consent')), 1)

    def test_signed_signer_not_changed(self):
        """M1 ②: who signed, and the signers of a signed request, are not changed, administrators included."""
        admin = self._sign_admin()
        sign_request = self._labor_request()
        sign_request.action_send()
        first, second = sign_request.signer_ids.sorted('sequence')
        self._sign(first)
        for vals in ({'partner_id': self.user_b.partner_id.id}, {'role_id': self.role_company.id}):
            with self.assertRaises((AccessError, UserError)):
                first.with_user(admin).write(vals)
            with self.assertRaises((AccessError, UserError)):
                first.sudo().write(vals)
        with self.assertRaises((AccessError, UserError)):
            sign_request.with_user(admin).write(
                {'signer_ids': [Command.update(first.id, {'partner_id': self.user_b.partner_id.id})]})
        self._sign(second)
        with self.assertRaises((AccessError, UserError)):
            second.with_user(admin).write({'partner_id': self.user_b.partner_id.id})
        self.assertEqual(first.partner_id, self.user_a.partner_id)

    def test_evidence_attachments_locked(self):
        """M1 ③: once sent, the files of the document and of its original are not rewritten nor deleted."""
        admin = self._sign_admin()
        sign_request = self._labor_request()
        Attachment = self.env['ir.attachment'].sudo()

        def files(field):
            return Attachment.search([('res_model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id),
                                      ('res_field', '=', field)])
        # a draft: its document is replaced
        files('data').with_user(admin).write({'raw': self.pdf})
        sign_request.action_send()
        for field in ('data', 'wepeace_original_data'):
            attachment = files(field)
            self.assertTrue(attachment, field)
            with self.assertRaises(AccessError):
                attachment.with_user(admin).write({'raw': b'%PDF-1.4 forged'})
            with self.assertRaises(AccessError):
                attachment.with_user(admin).unlink()
        self._sign_all(sign_request)
        with self.assertRaises(AccessError):
            files('data').with_user(admin).write({'raw': b'%PDF-1.4 forged'})
        self.assertEqual(bytes(sign_request.wepeace_original_data), self.pdf)

    def test_original_hash_kept(self):
        """M1 ④: the hash of the original is kept with it, and neither is changed once kept."""
        sign_request = self._labor_request()
        self.assertFalse(sign_request.wepeace_original_hash)
        sign_request.action_send()
        self.assertEqual(sign_request.wepeace_original_hash, hashlib.sha256(self.pdf).hexdigest())
        for vals in ({'wepeace_original_hash': '0' * 64}, {'wepeace_original_data': self.data}):
            with self.assertRaises((AccessError, UserError)):
                sign_request.sudo().write(vals)
            with self.assertRaises((AccessError, UserError)):
                sign_request.with_user(self.hr_user).write(vals)
        with self.assertRaises(AccessError):
            self.env['sign.oca.request'].with_user(self.hr_user).create(
                {'name': 'x', 'data': self.data, 'wepeace_original_hash': '0' * 64})

    def test_logs_kept_on_uninstall(self):
        """M2: uninstalling the module keeps the log lines of its actions (their value stays as it is)."""
        sign_request = self._labor_request()
        sign_request.action_send()
        self._consent(sign_request.signer_ids.sorted('sequence')[0])
        consent = self._logs(sign_request, 'wepeace_consent')
        self.assertTrue(consent)
        values = self.env['ir.model.fields.selection'].search([
            ('field_id.model', '=', 'sign.oca.request.log'), ('field_id.name', '=', 'action'),
            ('value', 'like', 'wepeace_%')])
        self.assertTrue(values)
        values._process_ondelete()
        self.assertTrue(consent.exists())
        self.env.invalidate_all()
        self.assertEqual(consent.action, 'wepeace_consent')

    def test_upgrade_from_a(self):
        """M3: the requests made before this module (the four states, one made for a contract deleted since)
        get the new fields computed without an error, empty; the signed one is filed with the button."""
        employee = self.env['hr.employee'].create({'name': 'Gone', 'user_id': False})
        version = employee.version_id
        requests = self.env['sign.oca.request']
        for state in ('1_draft', '0_sent', '2_signed', '3_cancel'):
            sign_request = self._request([(self.user_a.partner_id, self.role_employee, 10)], record=version)
            requests |= sign_request
            if state != '1_draft':
                sign_request.action_send()
            if state == '2_signed':
                self._sign_all(sign_request)
            elif state == '3_cancel':
                sign_request.cancel()
        requests.flush_recordset()
        # as before wepeace_sign: the new columns empty, the contract deleted since
        self.env.cr.execute(
            "UPDATE sign_oca_request SET wepeace_document_type_id = NULL, wepeace_date_start = NULL, "
            "wepeace_date_end = NULL, record_ref = %s WHERE id IN %s",
            (f'hr.version,{version.id + 100000}', tuple(requests.ids)))
        self.env.cr.execute(
            "DELETE FROM wepeace_document_link WHERE res_model = 'sign.oca.request' AND res_id IN %s",
            (tuple(requests.ids),))
        self.env.invalidate_all()
        Request = self.env['sign.oca.request']
        for fname in ('wepeace_document_type_id', 'wepeace_date_start', 'wepeace_date_end'):
            self.env.add_to_compute(Request._fields[fname], requests)
        requests.flush_recordset()
        self.env.invalidate_all()
        for sign_request in requests:
            self.assertFalse(sign_request.wepeace_date_start)
            self.assertFalse(sign_request.wepeace_document_type_id)
        signed = requests.filtered(lambda r: r.state == '2_signed')
        self.assertFalse(signed.wepeace_is_filed)
        # the type of an old signed request is set by a sign administrator (the users edit drafts only)
        admin = self._sign_admin()
        signed.with_user(admin).write({'wepeace_document_type_id': self.type_labor.id})
        signed.with_user(admin).action_wepeace_file_documents()
        self.assertEqual(len(self._filed(signed)), 2)

    def test_filing_unexpected_error_keeps_signature(self):
        """S2: any error of the filing keeps the signature; a serialization failure is not swallowed."""
        RequestModel = type(self.env['sign.oca.request'])
        sign_request = self._labor_request()
        sign_request.action_send()

        def fail(record):
            raise KeyError('unexpected')
        with patch.object(RequestModel, '_wepeace_file_documents', fail), mute_logger(
                'odoo.addons.wepeace_sign.models.sign_oca_request'):
            self._sign_all(sign_request)
        self.assertEqual(sign_request.state, '2_signed')
        self.assertTrue(sign_request.activity_ids)

        def conflict(record):
            raise psycopg2.errors.SerializationFailure('could not serialize access')
        with patch.object(RequestModel, '_wepeace_file_documents', conflict), \
                self.assertRaises(psycopg2.errors.SerializationFailure):
            sign_request._wepeace_file_signed()

    def test_new_company_sends_copy(self):
        """S3: a company made after the install sends the signed document to the signers too."""
        company = self.env['res.company'].create({'name': 'New company'})
        self.assertTrue(company.sign_oca_send_sign_request_copy)

    # ---------------------------------------------------------------- refusal (B2)

    def _first(self, sign_request):
        return sign_request.signer_ids.sorted('sequence')[0]

    def _decline_url(self, signer):
        return f'/wepeace_sign/decline/{signer.id}/{signer.sudo().access_token}'

    def _csrf(self, url):
        return CSRF.search(self.url_open(url).text).group(1)

    def test_decline_requires_reason(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = self._first(sign_request)
        # the consent page links to the refusal form
        self.assertIn(self._decline_url(signer), self.url_open(signer.sudo().access_url).text)
        page = self.url_open(self._decline_url(signer))
        self.assertIn('name="reason"', page.text)
        csrf = CSRF.search(page.text).group(1)
        response = self.url_open(self._decline_url(signer), data={'csrf_token': csrf, 'reason': '   '})
        self.assertIn('alert-danger', response.text)
        # without the CSRF token: refused
        self.assertEqual(self.url_open(self._decline_url(signer), data={'reason': 'No'}).status_code, 400)
        self.assertEqual(sign_request.state, '0_sent')
        self.assertFalse(self._logs(sign_request, 'wepeace_decline'))
        with self.assertRaises(UserError):
            signer.sudo()._wepeace_decline(signer.sudo().access_token, '')

    def test_decline_notifies_requester(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = self._first(sign_request)
        url = self._decline_url(signer)
        response = self.url_open(url, data={'csrf_token': self._csrf(url), 'reason': 'Wrong salary <b>x</b>'},
                                 headers={'User-Agent': 'DeclineTest/1.0'})
        self.assertIn('o_wepeace_sign_declined', response.text)
        self.env.invalidate_all()
        self.assertEqual(sign_request.state, '4_refused')
        log = self._logs(sign_request, 'wepeace_decline')
        self.assertEqual(len(log), 1)
        self.assertEqual(log.wepeace_reason, 'Wrong salary <b>x</b>')
        self.assertEqual(log.partner_id, self.user_a.partner_id)
        self.assertEqual(log.user_agent, 'DeclineTest/1.0')
        message = self.env['mail.message'].search([
            ('model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id),
            ('partner_ids', 'in', self.hr_user.partner_id.id)])
        self.assertEqual(len(message), 1)
        self.assertIn('Wrong salary &lt;b&gt;x&lt;/b&gt;', message.body)
        self.assertIn(self.user_a.partner_id.name, message.body)
        # the link now shows the closed page, and nobody signs
        self.assertIn('o_wepeace_sign_closed', self.url_open(signer.sudo().access_url).text)
        with self.assertRaises((UserError, ValidationError)):
            self._sign(sign_request.signer_ids.sorted('sequence')[1])

    def test_decline_after_sign_or_twice_refused(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        first, second = sign_request.signer_ids.sorted('sequence')
        self._sign(first)
        with self.assertRaises(UserError):
            first.sudo()._wepeace_decline(first.sudo().access_token, 'Changed my mind')
        second.sudo()._wepeace_decline(second.sudo().access_token, 'No')
        with self.assertRaises(UserError):
            second.sudo()._wepeace_decline(second.sudo().access_token, 'No again')
        self.assertEqual(len(self._logs(sign_request, 'wepeace_decline')), 1)
        # a wrong token refuses nothing
        other = self._labor_request()
        other.action_send()
        with self.assertRaises(AccessError):
            self._first(other).sudo()._wepeace_decline('wrong-token', 'No')
        self.assertEqual(other.state, '0_sent')

    def test_decline_and_sign_concurrent(self):
        """The refusal and the signature take the same updating lock (a second transaction is retried, see the
        README); one after the other, the second is refused."""
        RequestModel = type(self.env['sign.oca.request'])
        locked = []
        original_lock = RequestModel._wepeace_lock

        def lock(record):
            locked.append(record.id)
            return original_lock(record)
        sign_request = self._labor_request()
        sign_request.action_send()
        first = self._first(sign_request)
        self._consent(first)
        with patch.object(RequestModel, '_wepeace_lock', lock):
            first.sudo()._wepeace_decline(first.sudo().access_token, 'No')
        self.assertIn(sign_request.id, locked)
        with self.assertRaises((UserError, ValidationError)):
            self._sign(first, consent=False)
        self.assertFalse(first.signed_on)

    def test_decline_only_on_signing_turn(self):
        """S1: only a signer whose turn it is refuses: not the next one in the order, not one who no longer signs."""
        sign_request = self._labor_request()
        sign_request.action_send()
        first, second = sign_request.signer_ids.sorted('sequence')
        with self.assertRaises(UserError):
            second.sudo()._wepeace_decline(second.sudo().access_token, 'Not my turn')
        self.assertEqual(sign_request.state, '0_sent')
        self.assertFalse(self._logs(sign_request, 'wepeace_decline'))
        # the page of the next signer has no refusal button, and the refusal route shows the closed page
        self.assertNotIn(self._decline_url(second), self.url_open(second.sudo().access_url).text)
        self.assertIn('o_wepeace_sign_closed', self.url_open(self._decline_url(second)).text)
        self.assertIn(self._decline_url(first), self.url_open(first.sudo().access_url).text)

    def test_decline_refused_once_any_signer_signed(self):
        """S1: under the 'any' policy, once one signer of the order signed, the other no longer signs nor refuses."""
        other = self.env['res.partner'].create({'name': 'Other signer', 'email': 'o@example.com'})
        sign_request = self._request([
            (self.user_a.partner_id, self.role_employee, 10),
            (self.user_ceo.partner_id, self.role_company, 20),
        ], record=self.employee_a)
        sign_request.signer_ids.write({'sequence_policy': 'any'})
        sign_request.write({'signer_ids': [Command.create({
            'partner_id': other.id, 'role_id': self.role_employee.id, 'sequence': 10, 'sequence_policy': 'any'})]})
        sign_request.action_send()
        signer_a = sign_request.signer_ids.filtered(lambda s: s.partner_id == self.user_a.partner_id)
        signer_other = sign_request.signer_ids.filtered(lambda s: s.partner_id == other)
        self._sign(signer_a)
        with self.assertRaises(UserError):
            signer_other.sudo()._wepeace_decline(signer_other.sudo().access_token, 'Too late')
        self.assertEqual(sign_request.state, '0_sent')
        self.assertIn('o_wepeace_sign_closed', self.url_open(signer_other.sudo().access_url).text)
        self.assertIn('o_wepeace_sign_closed', self.url_open(self._decline_url(signer_other)).text)

    def test_decline_closed_meanwhile_shows_closed_page(self):
        """N2: closed by another transaction between the check and the refusal: the closed page, not an error."""
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = self._first(sign_request)
        url = self._decline_url(signer)
        csrf = self._csrf(url)
        SignerModel = type(self.env['sign.oca.request.signer'])

        def closed(record, access_token, reason):
            raise UserError('closed meanwhile')
        with patch.object(SignerModel, '_wepeace_decline', closed), mute_logger('odoo.http'):
            response = self.url_open(url, data={'csrf_token': csrf, 'reason': 'No'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('o_wepeace_sign_closed', response.text)

    def test_decline_notify_failure_rolls_back_writes(self):
        """A refusal whose notification fails writes nothing: the request stays sent, no refusal is logged."""
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = self._first(sign_request)
        url = self._decline_url(signer)
        csrf = self._csrf(url)
        RequestModel = type(self.env['sign.oca.request'])

        def failing(record, make_body):
            raise UserError('notification failed')
        with patch.object(RequestModel, '_wepeace_notify_requesters', failing), mute_logger('odoo.http'):
            response = self.url_open(url, data={'csrf_token': csrf, 'reason': 'No'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('o_wepeace_sign_closed', response.text)
        self.env.invalidate_all()
        self.assertEqual(sign_request.state, '0_sent')
        self.assertFalse(self._logs(sign_request, 'wepeace_decline'))

    # ---------------------------------------------------------------- deadline (B2)

    def test_deadline_default_and_send(self):
        sign_request = self._labor_request()
        self.assertEqual(sign_request.wepeace_expire_date, sign_request._wepeace_today() + timedelta(days=14))
        sign_request.wepeace_expire_date = sign_request._wepeace_today() - timedelta(days=1)
        with self.assertRaises(UserError):
            sign_request.action_send()
        sign_request.wepeace_expire_date = sign_request._wepeace_today()
        sign_request.action_send()
        # set on a draft only
        with self.assertRaises(UserError):
            sign_request.with_user(self.hr_user).write({'wepeace_expire_date': '2030-01-01'})
        # the invitation tells the deadline
        message = self.env['mail.message'].search(
            [('partner_ids', 'in', self.user_a.partner_id.id)], order='id desc', limit=1)
        env = self.env(context={'lang': self.user_a.partner_id.lang or 'en_US'})
        self.assertIn(format_date(env, sign_request.wepeace_expire_date), message.body)

    def _past_due(self, days=1):
        sign_request = self._labor_request()
        sign_request.action_send()
        self.env.cr.execute('UPDATE sign_oca_request SET wepeace_expire_date = %s WHERE id = %s',
                            (sign_request._wepeace_today() - timedelta(days=days), sign_request.id))
        sign_request.invalidate_recordset(['wepeace_expire_date'])
        return sign_request

    def test_expire_cron(self):
        calls = []

        def progress(cron, processed=0, remaining=None, deactivate=False):
            calls.append(remaining)
            return 60.0
        self.startPatcher(patch.object(type(self.env['ir.cron']), '_commit_progress', progress))
        self.env.company.partner_id.tz = 'Asia/Seoul'
        late = self._past_due() | self._past_due(days=3)
        on_time = self._labor_request()
        on_time.action_send()
        draft = self._labor_request()
        for records, deadline in ((late, '2026-03-08'), (on_time | draft, '2026-03-10')):
            self.env.cr.execute('UPDATE sign_oca_request SET wepeace_expire_date = %s WHERE id IN %s',
                                (deadline, tuple(records.ids)))
        (late | on_time | draft).invalidate_recordset(['wepeace_expire_date'])
        # 12:00 UTC on the 10th = 21:00 in Seoul: the deadline day is not over
        with freeze_time('2026-03-10 12:00:00'):
            self.assertEqual(self.env['sign.oca.request']._cron_wepeace_expire(batch_size=1), 2)
        self.assertEqual(set(late.mapped('state')), {'5_expired'})
        self.assertEqual(on_time.state, '0_sent')
        self.assertEqual(draft.state, '1_draft')
        self.assertGreaterEqual(len(calls), 2)
        self.assertTrue(all(remaining is not None for remaining in calls))
        for sign_request in late:
            self.assertEqual(len(self._logs(sign_request, 'wepeace_expire')), 1)
            self.assertTrue(self.env['mail.message'].search_count([
                ('model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id),
                ('partner_ids', 'in', self.hr_user.partner_id.id)]))
        # 15:00 UTC on the 10th = the 11th in Seoul: now past
        with freeze_time('2026-03-10 15:00:00'):
            self.assertEqual(self.env['sign.oca.request']._cron_wepeace_expire(), 1)
        self.assertEqual(on_time.state, '5_expired')
        # the cron again: nothing more
        self.assertEqual(self.env['sign.oca.request']._cron_wepeace_expire(), 0)
        self.assertTrue(self.env.ref('wepeace_sign.ir_cron_wepeace_sign_expire').active)

    def test_expired_link_before_cron(self):
        sign_request = self._past_due()
        self.assertEqual(sign_request.state, '0_sent')
        signer = self._first(sign_request)
        page = self.url_open(signer.sudo().access_url)
        self.assertIn('o_wepeace_sign_expired', page.text)
        self.assertNotIn('initDocumentToSign', page.text)
        # consent, refusal and signature refused
        self.assertFalse(signer.sudo()._wepeace_record_consent(signer.sudo().access_token))
        self.assertFalse(self._logs(sign_request, 'wepeace_consent'))
        self.assertIn('o_wepeace_sign_expired', self.url_open(self._decline_url(signer)).text)
        with self.assertRaises(UserError):
            signer.sudo()._wepeace_decline(signer.sudo().access_token, 'No')
        with self.assertRaises(UserError):
            signer.sudo().action_sign(self._items(signer), access_token=signer.sudo().access_token)
        self.assertEqual(sign_request.state, '0_sent')

    def test_expire_cron_isolates_failures(self):
        """S2: a request whose expiry fails is skipped, the others expire."""
        first = self._past_due()
        second = self._past_due()
        RequestModel = type(self.env['sign.oca.request'])
        original = RequestModel._wepeace_expire

        def expire(record):
            if record.id == first.id:
                raise ValueError('broken request')
            return original(record)
        self.startPatcher(patch.object(type(self.env['ir.cron']), '_commit_progress',
                                       lambda cron, processed=0, remaining=None, deactivate=False: 60.0))
        with patch.object(RequestModel, '_wepeace_expire', expire), \
                mute_logger('odoo.addons.wepeace_sign.models.sign_oca_request'):
            self.assertEqual(self.env['sign.oca.request']._cron_wepeace_expire(), 1)
        self.assertEqual(first.state, '0_sent')
        self.assertEqual(second.state, '5_expired')

    def test_expire_date_index(self):
        """N1: the cron reads the sent requests by deadline through an index."""
        self.env.cr.execute("SELECT indexdef FROM pg_indexes WHERE tablename = 'sign_oca_request' "
                            "AND indexdef LIKE '%%wepeace_expire_date%%'")
        self.assertTrue(self.env.cr.fetchall())

    # ---------------------------------------------------------------- send again (B2)

    def test_resend_from_original(self):
        """Sent again from the kept original: the signature made on the first request does not follow."""
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign(self._first(sign_request))
        self.assertNotEqual(bytes(sign_request.data), self.pdf)
        # its responsible follows it, as when they create it on the screen
        sign_request.message_subscribe(partner_ids=self.hr_user.partner_id.ids)
        action = sign_request.with_user(self.hr_user).action_wepeace_resend()
        new = self.env['sign.oca.request'].browse(action['res_id'])
        self.assertEqual(sign_request.state, '3_cancel')
        self.assertEqual(new.state, '1_draft')
        self.assertEqual(bytes(new.data), self.pdf)
        self.assertEqual(new.wepeace_resent_from_id, sign_request)
        self.assertEqual(new.wepeace_document_type_id, sign_request.wepeace_document_type_id)
        self.assertEqual(new.record_ref, sign_request.record_ref)
        self.assertEqual(set(new.signatory_data), set(sign_request.signatory_data))
        self.assertFalse([item for item in new.signatory_data.values() if item.get('value')])
        self.assertEqual(new.signer_ids.mapped('partner_id'), sign_request.signer_ids.mapped('partner_id'))
        self.assertFalse(new.signer_ids.filtered('signed_on'))
        self.assertEqual(new.wepeace_expire_date, new._wepeace_today() + timedelta(days=14))
        self.assertEqual(len(self._logs(sign_request, 'wepeace_resend')), 1)
        # the new one is sent and signed as any request
        new.action_send()
        self._sign_all(new)
        self.assertEqual(new.state, '2_signed')
        # a changed original is not sent again
        other = self._labor_request()
        other.action_send()
        other.invalidate_recordset()
        self.env.cr.execute('UPDATE sign_oca_request SET wepeace_original_hash = %s WHERE id = %s',
                            ('0' * 64, other.id))
        other.invalidate_recordset()
        with self.assertRaises(UserError):
            other.action_wepeace_resend()
        # a signed request is never sent again; who did not send it neither
        with self.assertRaises(UserError):
            new.action_wepeace_resend()
        sent = self._labor_request()
        sent.action_send()
        with self.assertRaises(AccessError):
            sent.with_user(self.user_b).action_wepeace_resend()

    def test_resend_tokens(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        old_signer = self._first(sign_request)
        old_token = old_signer.sudo().access_token
        sign_request.action_wepeace_resend()
        new = self.env['sign.oca.request'].search([('wepeace_resent_from_id', '=', sign_request.id)])
        new.action_send()
        new_signer = self._first(new)
        self.assertTrue(new_signer.sudo().access_token)
        self.assertNotEqual(new_signer.sudo().access_token, old_token)
        self.assertIn('o_wepeace_sign_closed', self.url_open(f'/sign_oca/document/{old_signer.id}/{old_token}').text)

    def test_resend_keeps_followers(self):
        sign_request = self._labor_request()
        follower = self.env['res.partner'].create({'name': 'Payroll follower', 'email': 'pf@example.com'})
        sign_request.message_subscribe(partner_ids=follower.ids)
        sign_request.action_send()
        first = self._first(sign_request).sudo()
        first._wepeace_decline(first.access_token, 'No')
        self.assertEqual(sign_request.state, '4_refused')
        new = self.env['sign.oca.request'].browse(sign_request.action_wepeace_resend()['res_id'])
        self.assertIn(follower, new.message_partner_ids)
        self.assertLessEqual(sign_request.message_partner_ids, new.message_partner_ids)
        self.assertEqual(sign_request.state, '4_refused')

    def test_resend_twice(self):
        sign_request = self._past_due()
        first = sign_request.action_wepeace_resend()
        second = sign_request.action_wepeace_resend()
        self.assertEqual(first['res_id'], second['res_id'])
        self.assertEqual(self.env['sign.oca.request'].search_count(
            [('wepeace_resent_from_id', '=', sign_request.id)]), 1)
        # the link is set by Send Again only
        with self.assertRaises(AccessError):
            self.env['sign.oca.request'].browse(first['res_id']).with_user(self.hr_user).write(
                {'wepeace_resent_from_id': False})

    def test_resend_past_due_expires(self):
        """N3: a sent request past its deadline, not closed by the cron yet, is expired (not cancelled) when sent
        again."""
        sign_request = self._past_due()
        sign_request.action_wepeace_resend()
        self.assertEqual(sign_request.state, '5_expired')
        self.assertEqual(len(self._logs(sign_request, 'wepeace_expire')), 1)
        self.assertFalse(self._logs(sign_request, 'cancel'))

    # ---------------------------------------------------------------- closed evidence

    def _signed_request(self):
        sign_request = self._labor_request()
        sign_request.action_send()
        self._sign_all(sign_request)
        self.assertEqual(sign_request.state, '2_signed')
        return sign_request

    def test_signed_request_locked_for_admins(self):
        sign_request = self._signed_request()
        admin = self._sign_admin()
        superadmin = self.env.ref('base.user_admin')
        values = [
            {'name': 'Changed'},
            {'record_ref': f'res.partner,{self.customer.id}'},
            {'user_id': self.user_b.id},
            {'company_id': self.env['res.company'].create({'name': 'Other co'}).id},
            {'filename': 'other.pdf'},
            {'template_id': False},
            {'wepeace_expire_date': '2030-01-01'},
            {'invitation_message': '<p>x</p>'},
            {'ask_location': True},
        ]
        for vals in values:
            for user in (admin, superadmin):
                with self.subTest(vals=vals, user=user.login), self.assertRaises((UserError, AccessError)):
                    sign_request.with_user(user).write(vals)
            with self.subTest(vals=vals, user='sudo'), self.assertRaises((UserError, AccessError)):
                sign_request.sudo().write(vals)
        for vals in ({'state': '3_cancel'}, {'data': self.data}, {'current_hash': 'x'}, {'signatory_data': {}}):
            with self.subTest(vals=vals), self.assertRaises((UserError, AccessError)):
                sign_request.sudo().write(vals)
        sign_request.invalidate_recordset()
        self.assertEqual(sign_request.name, 'Employment contract')
        self.assertEqual(sign_request.user_id, self.hr_user)
        # archiving and the chatter stay
        sign_request.with_user(admin).action_archive()
        self.assertFalse(sign_request.active)
        sign_request.with_user(admin).message_post(body='note')

    def test_closed_requests_never_cancelled(self):
        admin = self._sign_admin()
        signed = self._signed_request()
        refused = self._labor_request()
        refused.action_send()
        self._first(refused).sudo()._wepeace_decline(self._first(refused).sudo().access_token, 'No')
        expired = self._past_due()
        expired._wepeace_expire()
        self.assertEqual((signed.state, refused.state, expired.state), ('2_signed', '4_refused', '5_expired'))
        for sign_request in signed | refused | expired:
            for record in (sign_request.with_user(admin), sign_request.with_user(self.env.ref('base.user_admin')),
                           sign_request.sudo()):
                with self.subTest(state=sign_request.state, user=record.env.uid), self.assertRaises(UserError):
                    record.cancel()
        self.assertEqual((signed.state, refused.state, expired.state), ('2_signed', '4_refused', '5_expired'))

    def test_signers_not_moved_to_signed_request(self):
        """M1: no signer is added to a signed request, nor moved to it from another, nor removed from it (sudo too)."""
        signed = self._signed_request()
        other = self._labor_request()
        with self.assertRaises(UserError):
            self.env['sign.oca.request.signer'].sudo().create({
                'request_id': signed.id, 'partner_id': self.customer_contact.id, 'role_id': self.role_employee.id})
        with self.assertRaises(UserError):
            other.signer_ids[:1].sudo().write({'request_id': signed.id})
        with self.assertRaises(UserError):
            signed.signer_ids[:1].sudo().unlink()
        self.assertEqual(len(signed.signer_ids), 2)

    def test_signed_files_locked_for_superuser(self):
        """M2: the files of a signed request are not replaced nor deleted, as superuser too; moving them to another
        storage (same content) still works. The last signature writes the document before the request is signed."""
        signed = self._signed_request()
        files = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'sign.oca.request'), ('res_id', '=', signed.id),
            ('res_field', 'in', ['data', 'wepeace_original_data'])])
        self.assertEqual(len(files), 2)
        for attachment in files:
            with self.subTest(field=attachment.res_field), self.assertRaises(AccessError):
                attachment.write({'raw': b'%PDF-1.4 other'})
            with self.subTest(field=attachment.res_field), self.assertRaises(AccessError):
                attachment.unlink()
        checksums = files.mapped('checksum')
        files._migrate()
        self.assertEqual(files.mapped('checksum'), checksums)

    def test_partner_merge_with_signed_request(self):
        """S1: merging contacts moves the record of a signed request to the contact kept."""
        partner_a = self.env['res.partner'].create({'name': 'Dup A', 'email': 'dup@example.com'})
        partner_b = self.env['res.partner'].create({'name': 'Dup B', 'email': 'dup@example.com'})
        sign_request = self._request([(self.customer_contact, self.role_employee, 10)], record=partner_a,
                                     doc_type=self.type_contract, wepeace_date_start='2026-01-01',
                                     wepeace_date_end='2026-12-31')
        sign_request.action_send()
        self._sign_all(sign_request)
        self.assertEqual(sign_request.state, '2_signed')
        wizard = self.env['base.partner.merge.automatic.wizard'].create({})
        wizard._merge((partner_a | partner_b).ids, partner_b)
        sign_request.invalidate_recordset()
        self.assertEqual(sign_request.record_ref, partner_b)
        notes = sign_request.message_ids.filtered(lambda m: 'Dup A' in (m.body or '') and 'Dup B' in (m.body or ''))
        self.assertEqual(len(notes), 1)
        # outside of a merge, the record stays as signed
        with self.assertRaises(UserError):
            sign_request.sudo().write({'record_ref': f'res.partner,{self.customer.id}'})
        # the merge mark alone opens nothing: not without sudo, not another model, not another field
        merging = sign_request.with_context(wepeace_sign_partner_merge=True)
        target = f'res.partner,{self.customer.id}'
        for user in (self.hr_user, self._sign_admin()):
            with self.subTest(user=user.login), self.assertRaises((UserError, AccessError)):
                merging.with_user(user).write({'record_ref': target})
        with self.assertRaises(UserError):
            merging.sudo().write({'record_ref': f'hr.employee,{self.employee_a.id}'})
        with self.assertRaises(UserError):
            merging.sudo().write({'record_ref': target, 'name': 'Changed'})
        sign_request.invalidate_recordset()
        self.assertEqual(sign_request.record_ref, partner_b)

    def test_signed_chatter_kept(self):
        """S2: the chatter of a signed request is written (filing notes, messages), never emptied."""
        signed = self._signed_request()
        signed.message_post(body='note after signing')
        signed._message_log(body='log after signing')
        signed.message_subscribe(partner_ids=self.customer.ids)
        with self.assertRaises(UserError):
            signed.sudo().write({'message_ids': [Command.clear()]})
        with self.assertRaises(UserError):
            signed.sudo().write({'message_ids': [Command.unlink(signed.message_ids[:1].id)]})

    def test_filed_type_locked_for_superuser(self):
        """nit: once filed, the filing type and dates of a signed request stay, as superuser too."""
        signed = self._signed_request()
        self.assertTrue(signed.wepeace_is_filed)
        with self.assertRaises(UserError):
            signed.sudo().write({'wepeace_document_type_id': self.type_contract.id})

    def test_resend_expiry_does_not_notify_sender(self):
        """nit: who sends a past due request again is not told it expired."""
        sign_request = self._past_due()
        count = self.env['mail.message'].search_count([
            ('model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id),
            ('partner_ids', 'in', self.hr_user.partner_id.id)])
        sign_request.action_wepeace_resend()
        self.assertEqual(sign_request.state, '5_expired')
        self.assertEqual(self.env['mail.message'].search_count([
            ('model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id),
            ('partner_ids', 'in', self.hr_user.partner_id.id)]), count)

    def test_invitation_context_not_leaked(self):
        """nit: the model description of the invitation does not reach another notification made meanwhile."""
        from odoo.addons.wepeace_sign.models.mail_thread import MODEL_DESCRIPTION_KEY
        seen = []
        MailThread = type(self.env['mail.thread'])
        original = MailThread._notify_thread

        def notify(record, message, **kwargs):
            seen.append(record.env.context.get(MODEL_DESCRIPTION_KEY))
            return original(record, message, **kwargs)
        sign_request = self._labor_request()
        with patch.object(MailThread, '_notify_thread', notify):
            sign_request.action_send()
        self.assertTrue(seen)
        self.assertFalse(any(seen))

    def test_signer_default_request_refused(self):
        """M1 (3rd review): a signer made with the signed request as a default value is refused too."""
        signed = self._signed_request()
        admin = self._sign_admin()
        Signer = self.env['sign.oca.request.signer']
        for model in (Signer.with_user(admin), Signer.sudo()):
            with self.subTest(uid=model.env.uid), self.assertRaises((UserError, AccessError)):
                model.with_context(default_request_id=signed.id).create(
                    {'partner_id': self.customer_contact.id, 'role_id': self.role_employee.id})
        self.assertEqual(len(signed.signer_ids), 2)

    def test_exception_marks_not_forged(self):
        """M2 (3rd review): the marks of the storage move and of the contact merge are not made from outside."""
        signed = self._signed_request()
        files = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'sign.oca.request'), ('res_id', '=', signed.id), ('res_field', '=', 'data')])
        for key in ('wepeace_sign_storage_move', 'wepeace_sign_partner_merge'):
            with self.subTest(key=key), self.assertRaises(AccessError):
                files.with_context(**{key: True}).write({'raw': b'%PDF-1.4 other'})
        partner_a = self.env['res.partner'].create({'name': 'Forge A'})
        partner_b = self.env['res.partner'].create({'name': 'Forge B'})
        contract = self._request([(self.customer_contact, self.role_employee, 10)], record=partner_a,
                                 doc_type=self.type_contract, wepeace_date_start='2026-01-01',
                                 wepeace_date_end='2026-12-31')
        contract.action_send()
        self._sign_all(contract)
        with self.assertRaises(UserError):
            contract.sudo().with_context(wepeace_sign_partner_merge=True).write(
                {'record_ref': f'res.partner,{partner_b.id}'})
        contract.invalidate_recordset()
        self.assertEqual(contract.record_ref, partner_a)

    def test_signed_file_access_token(self):
        """S1 (3rd review): mail gives a large signed document an access token (as superuser)."""
        signed = self._signed_request()
        files = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'sign.oca.request'), ('res_id', '=', signed.id), ('res_field', '=', 'data')])
        files.generate_access_token()
        self.assertTrue(files.access_token)
        with self.assertRaises(AccessError):
            files.sudo().write({'access_token': 'x', 'name': 'other.pdf'})

    def test_cancel_button_hidden_when_closed(self):
        """nit: the Cancel button of sign_oca shows on drafts and sent requests only (refused, expired too)."""
        arch = self.env['sign.oca.request'].get_view(self.env.ref('sign_oca.sign_oca_request_form_view').id)['arch']
        button = re.search(r'<button[^>]*name="cancel"[^>]*>', arch).group(0)
        self.assertIn("invisible=\"state not in ['1_draft', '0_sent']\"", button)

    def test_open_requests_still_edited_and_cancelled(self):
        draft = self._labor_request()
        draft.with_user(self.hr_user).write({'name': 'Renamed', 'wepeace_expire_date': '2030-01-01'})
        self.assertEqual(draft.name, 'Renamed')
        draft.with_user(self.hr_user).cancel()
        self.assertEqual(draft.state, '3_cancel')
        sent = self._labor_request()
        sent.action_send()
        sent.with_user(self._sign_admin()).cancel()
        self.assertEqual(sent.state, '3_cancel')

    # ---------------------------------------------------------------- screens (rehearsal V2~V4)

    def test_template_filename_and_generate_wizard(self):
        """V3: a request made from a template (the generate wizard) keeps the file name of its document."""
        template = self.env['sign.oca.template'].create({
            'name': 'Contract template', 'data': self.data, 'filename': 'contract.pdf',
            'wepeace_document_type_id': self.type_contract.id})
        wizard = self.env['sign.oca.template.generate'].create({'template_id': template.id})
        sign_request = wizard._generate()
        self.assertEqual(sign_request.filename, 'contract.pdf')

    def test_certificate_dates_year_first(self):
        """V3: the certificate writes its dates year first (2026-12-14 05:37:20), in every language."""
        sign_request = self._signed_request()
        html = self.env['ir.actions.report']._render_qweb_html(
            'sign_oca.action_report_signature_certificate', sign_request.ids)[0].decode()
        self.assertRegex(html, r'\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')
        self.assertNotRegex(html, r'\b\d{2}-\d{2}-\d{4} \d{2}:\d{2}')

    def test_invitation_names_the_request(self):
        """V2: the header of the invitation names a signature request, not "document"."""
        sign_request = self._labor_request()
        sign_request.action_send()
        mail = self.env['mail.mail'].search(
            [('recipient_ids', 'in', self.user_a.partner_id.id)], order='id desc', limit=1)
        description = self.env['mail.thread'].with_context(lang=self.user_a.partner_id.lang or 'en_US') \
            ._get_model_description('sign.oca.request')
        self.assertIn(description, mail.body_html)
        self.assertNotIn('>document<', mail.body_html.replace(' ', ''))

    def test_refused_form_shows_reason(self):
        """V4: the requester reads the reason of the refusal on the request."""
        sign_request = self._labor_request()
        sign_request.action_send()
        signer = self._first(sign_request).sudo()
        signer._wepeace_decline(signer.access_token, 'Wrong salary')
        self.assertEqual(sign_request.with_user(self.hr_user).wepeace_decline_reason, 'Wrong salary')

    # ---------------------------------------------------------------- font and screen

    def test_text_font_korean(self):
        font = TTFont('wepeace_sign_test_font', file_path(TEXT_FONT_FILE))
        missing = [char for char in KOREAN_TEXT if char != ' ' and ord(char) not in font.face.charToGlyph]
        self.assertFalse(missing)
        sign_request = self._request([(self.user_a.partner_id, self.role_employee, 10)], record=self.employee_a)
        sign_request.action_send()
        self._sign(sign_request.signer_ids, value=KOREAN_TEXT)
        signed = bytes(sign_request.data)
        # embedded as a subset: six capital letters before the name of the font
        self.assertRegex(signed, rb'/BaseFont /[A-Z]{6}\+NanumGothic')
        size_font = len(signed)
        with patch.object(type(self.env['sign.oca.request']), '_get_text_font', lambda request: 'Helvetica'):
            helvetica = self._request([(self.user_a.partner_id, self.role_employee, 10)], record=self.employee_a)
            helvetica.action_send()
            self._sign(helvetica.signer_ids, value='My Name')
        _logger.info('wepeace_sign text font: signed PDF %s bytes with the subset font, %s with Helvetica '
                     '(original %s)', size_font, len(bytes(helvetica.data)), len(self.pdf))
        self.assertLess(size_font - len(bytes(helvetica.data)), 200_000)

    def test_sign_button_label(self):
        if not self.env['res.lang']._lang_get('ko_KR'):
            self.skipTest('ko_KR not installed')
        env = self.env(context={'lang': 'ko_KR'})
        for xmlid in ('sign_oca.sign_oca_request_form_view', 'sign_oca.sign_oca_request_tree_view',
                      'sign_oca.sign_oca_request_signer_form_view'):
            view = self.env.ref(xmlid)
            arch = env[view.model].get_view(view.id)['arch']
            self.assertIn('string="서명"', arch, xmlid)
        self.assertEqual(self.env.ref('sign_oca.sign_oca_root_menu').with_env(env).name, '전자서명')
