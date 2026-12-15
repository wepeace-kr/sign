from odoo import models


class SignOcaRole(models.Model):
    _inherit = 'sign.oca.role'

    def _get_partner_from_record(self, record):
        # also reached from the signer line of a draft (record of the request): computed on a record the user reads
        if self.partner_selection_policy == 'expression' and record:
            record.check_access('read')
        return super()._get_partner_from_record(record)
