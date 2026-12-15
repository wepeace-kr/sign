from odoo import api, models


class HrVersion(models.Model):
    _inherit = 'hr.version'

    @api.model
    def mail_allowed_qweb_expressions(self):
        # the employee signer of an employment contract (sign role expression), read field by field without eval
        return super().mail_allowed_qweb_expressions() + ('object.employee_id.work_contact_id.id',)
