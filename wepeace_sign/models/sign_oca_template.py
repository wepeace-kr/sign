from odoo import fields, models


class SignOcaTemplate(models.Model):
    _inherit = 'sign.oca.template'

    wepeace_document_type_id = fields.Many2one(
        'wepeace.document.type', 'Filing Document Type', ondelete='restrict',
        help='The requests made from this template are filed in Documents under this type once signed.')

    def _prepare_sign_oca_request_vals_from_record(self, record):
        # the sender reads the record the request is made from: the signers computed from it (an allowed expression
        # such as object.id reads no field) and the record of the request are never one the sender cannot read
        record.check_access('read')
        return super()._prepare_sign_oca_request_vals_from_record(record)
