from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    # B8: the signers get the signed document by mail, in the companies made after the install too
    sign_oca_send_sign_request_copy = fields.Boolean(default=True)
