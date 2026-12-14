import base64
import hashlib

from odoo import models
from odoo.exceptions import AccessError

from odoo.addons.wepeace_sign.models.sign_oca_request import EVIDENCE_FILE_FIELDS, wepeace_rules_off

# set by _migrate only: the files are moved to another storage, their content unchanged. The value is this object
# (compared with `is`): no context sent over RPC nor a server action can make it
STORAGE_MOVE_KEY = 'wepeace_sign_storage_move'
STORAGE_MOVE = object()
# what moving a file to another storage writes
STORAGE_MOVE_FIELDS = frozenset({'raw', 'datas', 'mimetype'})


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    def _wepeace_same_content(self, vals):
        """Whether vals writes these files again as they are (a move to another storage)."""
        if not vals.keys() <= STORAGE_MOVE_FIELDS:
            return False
        if 'raw' in vals:
            content = bytes(vals['raw'] or b'')
        elif 'datas' in vals:
            content = base64.b64decode(vals['datas'] or b'')
        else:
            return True
        checksum = hashlib.sha1(content).hexdigest()
        # sudo: ir.attachment - the checksum of these files
        return all(attachment.checksum == checksum for attachment in self.sudo())

    def _wepeace_sign_exception(self, vals):
        """The named ways the superuser writes the files of a signed request: moving them to another storage with
        the same content (_migrate), and giving them an access token (mail, for a large attachment)."""
        if not self.env.su or vals is None:
            return False
        if self.env.context.get(STORAGE_MOVE_KEY) is STORAGE_MOVE and self._wepeace_same_content(vals):
            return True
        return vals.keys() <= {'access_token'}

    def _wepeace_check_sign_evidence(self, vals=None):
        """The files of a sent sign request (its document and its original) are rewritten by the sign flow only
        (as superuser): who may write the request, a sign administrator, may not replace nor delete them. Once
        the request is signed, nobody does (the superuser included): the last signature writes the document before
        the request turns signed. Moving them to another storage keeps their content (_migrate)."""
        if not self.ids or wepeace_rules_off() or self._wepeace_sign_exception(vals):
            return
        # sudo: ir.attachment - which record and field these files belong to
        files = self.sudo().filtered(
            lambda a: a.res_model == 'sign.oca.request' and a.res_field in EVIDENCE_FILE_FIELDS and a.res_id)
        if not files:
            return
        # sudo: sign.oca.request - whether the requests of these files were sent
        requests = self.env['sign.oca.request'].sudo().with_context(active_test=False).browse(
            set(files.mapped('res_id'))).exists()
        if requests.filtered(lambda r: r.state == '2_signed' or (not self.env.su and r.state != '1_draft')):
            raise AccessError(self.env._('The files of a sent sign request are changed by the sign flow only.'))

    def _migrate(self):
        # the same content in another storage (force_storage): the files of a signed request move too
        return super(IrAttachment, self.with_context(**{STORAGE_MOVE_KEY: STORAGE_MOVE}))._migrate()

    def write(self, vals):
        self._wepeace_check_sign_evidence(vals)
        return super().write(vals)

    def unlink(self):
        self._wepeace_check_sign_evidence()
        return super().unlink()
