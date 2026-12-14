from odoo import models

from odoo.addons.wepeace_sign.models.sign_oca_request import PARTNER_MERGE_KEY, PartnerMerge


class BasePartnerMergeAutomaticWizard(models.TransientModel):
    _inherit = 'base.partner.merge.automatic.wizard'

    def _update_reference_fields(self, src_partners, dst_partner):
        # the merge writes the reference fields as superuser: the contact of a signed request moves with it
        merge = PartnerMerge(src_partners.ids, dst_partner.id)
        return super(BasePartnerMergeAutomaticWizard, self.with_context(**{PARTNER_MERGE_KEY: merge}))\
            ._update_reference_fields(src_partners, dst_partner)
