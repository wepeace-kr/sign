# Copyright 2023 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

import requests

from odoo.modules.registry import Registry
from odoo.tests.common import get_db_name
from odoo.tools import misc


class SignOcaSeatMixin:
    """WEPEACE only, to drop from the OCA pull request: the wepeace_seat
    module limits the number of users, which the test users exceed."""

    @classmethod
    def setUpClass(cls):
        registry = Registry(get_db_name())
        if "wepeace.seat" in registry:
            cls.classPatch(
                registry["wepeace.seat"],
                "_wepeace_check",
                lambda self, kind, before: None,
            )
        super().setUpClass()


class SignOcaCommon(SignOcaSeatMixin):
    @classmethod
    def setUpClass(cls):
        cls._super_send = requests.Session.send
        super().setUpClass()
        with open(misc.file_path(f"{cls.test_module}/tests/empty.pdf"), "rb") as pdf:
            cls.data = base64.b64encode(pdf.read()).decode()
        cls.role_customer = cls.env.ref("sign_oca.sign_role_customer")
        cls.partner = cls.env["res.partner"].create({"name": "Test partner"})
        cls.partner_child = cls.env["res.partner"].create(
            {"name": "Child partner", "parent_id": cls.partner.id}
        )
        # sign_role_supervisor is demo data — create manually in tests
        cls.role_supervisor = cls.env["sign.oca.role"].create(
            {
                "name": "Supervisor",
                "partner_selection_policy": "default",
                "default_partner_id": cls.partner.id,
            }
        )
        cls.role_child_partner = cls.env["sign.oca.role"].create(
            {
                "name": "Child partner",
                "partner_selection_policy": "expression",
                "expression_partner": "{{object.parent_id.id}}",
            }
        )

    @classmethod
    def _request_handler(cls, s, r, /, **kw):
        """Don't block external requests."""
        return cls._super_send(s, r, **kw)
