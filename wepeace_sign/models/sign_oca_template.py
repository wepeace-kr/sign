from odoo import fields, models


class SignOcaTemplate(models.Model):
    _inherit = 'sign.oca.template'

    wepeace_document_type_id = fields.Many2one(
        'wepeace.document.type', 'Filing Document Type', ondelete='restrict',
        help='The requests made from this template are filed in Documents under this type once signed.')
