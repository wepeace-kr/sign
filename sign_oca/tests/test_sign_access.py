# Copyright 2026 Data Dance s.r.o.
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

from odoo.exceptions import AccessError
from odoo.tools import misc

from odoo.addons.base.tests.common import BaseCommon

from .common import SignOcaSeatMixin


class TestSignAccess(SignOcaSeatMixin, BaseCommon):
    _test_user_groups = (
        "base.group_user",
        "base.group_partner_manager",
        "sign_oca.sign_oca_group_admin",
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with misc.file_open("sign_oca/tests/empty.pdf", "rb") as pdf:
            data = base64.b64encode(pdf.read()).decode()
        cls.role = cls.env.ref("sign_oca.sign_role_customer")
        cls.signer_partner = cls.env["res.partner"].create({"name": "Signer"})
        cls.sign_user = cls.env["res.users"].create(
            {
                "name": "Sign user",
                "login": "sign_oca_access_user",
                "group_ids": [(6, 0, cls.env.ref("sign_oca.sign_oca_group_user").ids)],
            }
        )
        cls.request = cls.env["sign.oca.request"].create(
            {
                "data": data,
                "name": "Access test",
                "signer_ids": [
                    (
                        0,
                        0,
                        {"partner_id": cls.signer_partner.id, "role_id": cls.role.id},
                    )
                ],
            }
        )
        cls.item = cls.request.add_item(
            {
                "field_id": cls.env.ref("sign_oca.sign_field_name").id,
                "role_id": cls.role.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
            }
        )
        cls.request.message_subscribe(partner_ids=cls.sign_user.partner_id.ids)
        cls.request.action_send()
        cls.signer = cls.request.signer_ids

    def _items(self):
        return {
            key: dict(val, value="Someone else")
            for key, val in self.signer.get_info()["items"].items()
        }

    def test_sign_on_behalf_of_another_partner_refused(self):
        """A back-office user cannot sign as a signer who is someone else."""
        signer = self.signer.with_user(self.sign_user)
        self.assertFalse(signer.is_allow_signature)
        with self.assertRaises(AccessError):
            signer.action_sign(self._items())
        with self.assertRaises(AccessError):
            signer.action_sign(self._items(), access_token="not-the-token")
        self.assertFalse(self.signer.signed_on)

    def test_sign_with_access_token(self):
        """The portal route signs with the signer's own token."""
        signer = self.signer.sudo()
        signer.action_sign(self._items(), access_token=self.signer.access_token)
        self.assertTrue(self.signer.signed_on)
        self.assertEqual(self.request.state, "2_signed")


class TestSignAccessCompanyContacts(SignOcaSeatMixin, BaseCommon):
    """Users whose partner is a contact of a company see their own requests,
    not the requests of the other contacts of that company."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        with misc.file_open("sign_oca/tests/empty.pdf", "rb") as pdf:
            data = base64.b64encode(pdf.read()).decode()
        role = cls.env.ref("sign_oca.sign_role_customer")
        company_partner = cls.env["res.partner"].create(
            {"name": "Same company", "is_company": True}
        )
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        sign_group = cls.env.ref("sign_oca.sign_oca_group_user")
        cls.signing_user = Users.create(
            {"name": "Signing colleague", "login": "sign_oca_colleague_a"}
        )
        cls.other_user = Users.create(
            {
                "name": "Other colleague",
                "login": "sign_oca_colleague_b",
                "group_ids": [(4, sign_group.id)],
            }
        )
        (cls.signing_user | cls.other_user).partner_id.parent_id = company_partner
        cls.request = cls.env["sign.oca.request"].create(
            {
                "data": data,
                "name": "Colleague contract",
                "signer_ids": [
                    (
                        0,
                        0,
                        {
                            "partner_id": cls.signing_user.partner_id.id,
                            "role_id": role.id,
                        },
                    )
                ],
            }
        )
        cls.request.add_item(
            {
                "field_id": cls.env.ref("sign_oca.sign_field_name").id,
                "role_id": role.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
            }
        )
        cls.request.action_send()

    def test_other_contact_of_the_company_reads_nothing(self):
        env = self.env(user=self.other_user)
        self.assertFalse(
            env["sign.oca.request"].search([("id", "=", self.request.id)])
        )
        self.assertFalse(
            env["sign.oca.request.signer"].search(
                [("request_id", "=", self.request.id)]
            )
        )
        self.assertFalse(
            env["sign.oca.request.log"].search([("request_id", "=", self.request.id)])
        )
        with self.assertRaises(AccessError):
            self.request.with_user(self.other_user).read(["name"])
        self.assertFalse(env["res.users"].sign_oca_request_user_count())

    def test_signer_sees_and_signs_their_request(self):
        sign_request = self.request.with_user(self.signing_user)
        self.assertEqual(sign_request.read(["name"])[0]["name"], "Colleague contract")
        self.assertEqual(sign_request.signer_id, self.request.signer_ids)
        self.assertTrue(sign_request.to_sign)
        counts = self.env(user=self.signing_user)[
            "res.users"
        ].sign_oca_request_user_count()
        self.assertEqual(sum(count["total_records"] for count in counts), 1)
