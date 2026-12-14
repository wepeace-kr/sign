from odoo import api, models


class WepeaceDocumentLink(models.Model):
    _inherit = 'wepeace.document.link'

    @api.model
    def _wepeace_linkable_models(self):
        # the filed signed document and its certificate link back to their sign request
        return [*super()._wepeace_linkable_models(), 'sign.oca.request']
