from odoo import api, models


class ResPartner(models.Model):
    _inherit = 'res.partner'

    @api.model
    def mail_allowed_qweb_expressions(self):
        # the contact itself as signer of a contract made from a contact (sign role expression)
        return super().mail_allowed_qweb_expressions() + ('object.id',)
