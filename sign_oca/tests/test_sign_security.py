# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json
from unittest.mock import patch

from psycopg2 import IntegrityError

from odoo import SUPERUSER_ID
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, tagged
from odoo.tools import misc, mute_logger

from .common import SignOcaSeatMixin


class SignSecurityCommon:
    @classmethod
    def _setup_sign_security(cls):
        with misc.file_open("sign_oca/tests/empty.pdf", "rb") as pdf:
            cls.data = base64.b64encode(pdf.read()).decode()
        cls.role = cls.env.ref("sign_oca.sign_role_customer")
        cls.signer_partner = cls.env["res.partner"].create({"name": "External signer"})
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        sign_user = cls.env.ref("sign_oca.sign_oca_group_user")
        cls.follower = Users.create(
            {
                "name": "Sign follower",
                "login": "sign_follower",
                "password": "sign_follower",
                "group_ids": [(6, 0, sign_user.ids)],
            }
        )
        cls.outsider = Users.create(
            {
                "name": "Sign outsider",
                "login": "sign_outsider",
                "password": "sign_outsider",
                "group_ids": [(6, 0, sign_user.ids)],
            }
        )
        cls.manager = Users.create(
            {
                "name": "HR manager",
                "login": "sign_manager",
                "password": "sign_manager",
                "email": "hr@example.com",
                "group_ids": [(6, 0, cls.env.ref("sign_oca.sign_oca_group_manager").ids)],
            }
        )
        cls.signer_user = Users.create(
            {
                "name": "Signing employee",
                "login": "sign_employee",
                "password": "sign_employee",
                "group_ids": [(6, 0, cls.env.ref("base.group_user").ids)],
            }
        )

    @classmethod
    def _create_sent_request(cls, partner, sender=None):
        env = cls.env(user=sender) if sender else cls.env
        sign_request = env["sign.oca.request"].create(
            {
                "data": cls.data,
                "name": "Security test",
                "signer_ids": [(0, 0, {"partner_id": partner.id, "role_id": cls.role.id})],
            }
        )
        sign_request.add_item(
            {
                "field_id": cls.env.ref("sign_oca.sign_field_name").id,
                "role_id": cls.role.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 30,
                "height": 10,
                "required": True,
            }
        )
        sign_request.message_subscribe(partner_ids=cls.follower.partner_id.ids)
        sign_request.action_send()
        return sign_request


@tagged("post_install", "-at_install")
class TestSignSecurity(SignOcaSeatMixin, HttpCase, SignSecurityCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_sign_security()
        cls.request = cls._create_sent_request(cls.signer_partner)
        cls.signer = cls.request.signer_ids

    def _items(self, signer, value="My Name"):
        return {
            key: dict(val, value=value)
            for key, val in signer.sudo().get_info()["items"].items()
        }

    def _portal_sign(self, signer, items):
        response = self.url_open(
            f"/sign_oca/sign/{signer.id}/{signer.sudo().access_token}",
            data=json.dumps({"params": {"items": items}}),
            headers={"Content-Type": "application/json", "User-Agent": "SignTest/1.0"},
        )
        response.raise_for_status()
        self.env.invalidate_all()
        return response.json()

    def _logs(self, action):
        return self.env["sign.oca.request.log"].search(
            [("request_id", "=", self.request.id), ("action", "=", action)]
        )

    def test_token_not_readable_by_follower(self):
        signer = self.signer.with_user(self.follower)
        self.env.invalidate_all()
        self.assertEqual(signer.partner_id, self.signer_partner)
        for field_name in ("access_token", "access_url"):
            with self.assertRaises(AccessError):
                signer.read([field_name])
        logs = self.env["sign.oca.request.log"].with_user(self.follower).search(
            [("request_id", "=", self.request.id)]
        )
        self.assertTrue(logs)
        with self.assertRaises(AccessError):
            logs.read(["access_token"])

    def test_sign_user_sends_request(self):
        """A user who is not a sign administrator sends a request: the token is
        created for them and the invitation holds the link."""
        sender = self.outsider
        sign_request = self._create_sent_request(self.signer_partner, sender=sender)
        signer = sign_request.signer_ids.sudo()
        self.assertTrue(signer.access_token)
        message = self._invitation(signer)
        self.assertEqual(len(message), 1)
        self.assertIn(signer.access_url, message.body)
        self.assertEqual(message.partner_ids, self.signer_partner)

    def _invitation(self, signer):
        """The invitation of the signer, found by its link whatever the language
        of its subject."""
        return (
            self.env["mail.message"]
            .sudo()
            .search(
                [
                    ("partner_ids", "in", signer.partner_id.ids),
                    ("body", "ilike", f"/sign_oca/document/{signer.id}/"),
                ]
            )
        )

    def test_sender_does_not_read_the_invitation(self):
        """The invitation holds the signer's link: the user who sends the
        request does not read it back from the messages, but the request says
        who sent it."""
        sign_request = self._create_sent_request(
            self.signer_partner, sender=self.outsider
        )
        signer = sign_request.signer_ids.sudo()
        invitation = self._invitation(signer)
        self.assertEqual(invitation.author_id, sign_request.company_id.partner_id)
        self.assertEqual(invitation.create_uid.id, SUPERUSER_ID)
        self.env.invalidate_all()
        messages = (
            self.env["mail.message"]
            .with_user(self.outsider)
            .search_read([], ["body", "subject"])
        )
        for message in messages:
            self.assertNotIn(signer.access_token, message["body"] or "")
        self.assertNotIn(invitation.id, [message["id"] for message in messages])
        note = sign_request.message_ids.filtered(
            lambda m: m.author_id == self.outsider.partner_id
            and self.signer_partner.name in (m.body or "")
        )
        self.assertTrue(note)
        self.assertNotIn(signer.access_token, note.body)
        validate = self.env["sign.oca.request.log"].search(
            [("request_id", "=", sign_request.id), ("action", "=", "validate")]
        )
        self.assertEqual(validate.uid, self.outsider)

    def test_next_invitation_not_readable_by_signer(self):
        """The invitation of the next signer is not readable by the signer whose
        signature sent it."""
        sign_request = self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Two signers",
                "signer_ids": [
                    (0, 0, {"partner_id": partner.id, "role_id": role.id, "sequence": seq})
                    for partner, role, seq in (
                        (self.signer_user.partner_id, self.role, 10),
                        (
                            self.signer_partner,
                            self.env.ref("sign_oca.sign_role_employee"),
                            20,
                        ),
                    )
                ],
            }
        )
        sign_request.action_send()
        first, second = sign_request.signer_ids.sorted("sequence")
        first.with_user(self.signer_user).action_sign({})
        invitation = self._invitation(second.sudo())
        self.assertTrue(invitation)
        self.env.invalidate_all()
        self.assertFalse(
            self.env["mail.message"]
            .with_user(self.signer_user)
            .search([("id", "in", invitation.ids)])
        )

    def test_other_user_refused_and_logged(self):
        self.authenticate("sign_follower", "sign_follower")
        result = self._portal_sign(self.signer, self._items(self.signer))
        self.assertEqual(result.get("result"), {})
        self.assertFalse(self.signer.signed_on)
        refused = self._logs("refuse")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused.uid, self.follower)
        self.assertEqual(refused.partner_id, self.follower.partner_id)
        self.assertEqual(refused.user_agent, "SignTest/1.0")

    def test_other_user_rpc_with_token_refused(self):
        """The token of a forwarded invitation does not let a logged-in user
        sign from the backend either."""
        self.authenticate("sign_follower", "sign_follower")
        with mute_logger("odoo.http"):
            response = self.url_open(
                "/web/dataset/call_kw/sign.oca.request.signer/action_sign",
                data=json.dumps(
                    {
                        "params": {
                            "model": "sign.oca.request.signer",
                            "method": "action_sign",
                            "args": [[self.signer.id], self._items(self.signer)],
                            "kwargs": {"access_token": self.signer.sudo().access_token},
                        }
                    }
                ),
                headers={"Content-Type": "application/json"},
            )
        self.assertIn("error", response.json())
        self.env.invalidate_all()
        self.assertFalse(self.signer.signed_on)

    def test_other_user_document_page_refused(self):
        self.authenticate("sign_outsider", "sign_outsider")
        response = self.url_open(self.signer.sudo().access_url)
        self.assertEqual(response.status_code, 403)
        response = self.url_open(
            f"/sign_oca/content/{self.signer.id}/{self.signer.sudo().access_token}"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(len(self._logs("refuse")), 2)

    def test_external_signer_not_logged_in(self):
        result = self._portal_sign(self.signer, self._items(self.signer))
        self.assertIn("result", result)
        self.assertTrue(self.signer.signed_on)
        self.assertEqual(self.request.state, "2_signed")
        sign_log = self._logs("sign")
        self.assertEqual(sign_log.partner_id, self.signer_partner)
        self.assertEqual(sign_log.user_agent, "SignTest/1.0")

    def test_signer_logged_in(self):
        sign_request = self._create_sent_request(self.signer_user.partner_id)
        signer = sign_request.signer_ids
        self.authenticate("sign_employee", "sign_employee")
        response = self.url_open(signer.sudo().access_url)
        self.assertEqual(response.status_code, 200)
        result = self._portal_sign(signer, self._items(signer))
        self.assertIn("result", result)
        self.assertEqual(sign_request.state, "2_signed")

    def test_text_value_markup_escaped(self):
        """reportlab reads markup in a paragraph: a typed value is only text."""
        value = '<img src="/nonexistent/file.png"/> <b>Name</b> & Co'
        result = self._portal_sign(self.signer, self._items(self.signer, value=value))
        self.assertIn("result", result)
        self.assertEqual(self.request.state, "2_signed")
        stored = next(iter(self.request.signatory_data.values()))
        self.assertEqual(stored["value"], value)

    def test_text_font_default(self):
        self.assertEqual(self.signer._getParagraphStyle().fontName, "Helvetica")
        self._portal_sign(self.signer, self._items(self.signer))
        self.assertNotIn(b"/Courier", self.request.data.content)

    def test_text_font_override(self):
        """An override of _get_text_font sets the font of the text fields."""
        self.assertNotIn(b"/Courier", base64.b64decode(self.data))
        with patch.object(
            type(self.env["sign.oca.request"]),
            "_get_text_font",
            lambda request: "Courier",
        ):
            self._portal_sign(self.signer, self._items(self.signer))
        self.assertEqual(self.request.state, "2_signed")
        self.assertIn(b"/BaseFont /Courier", self.request.data.content)

    def test_log_rules_follow_request_rules(self):
        """A user who sees only their own documents does not read the logs of
        requests they neither follow nor sign."""
        Log = self.env["sign.oca.request.log"]
        self.env.invalidate_all()
        self.assertFalse(
            Log.with_user(self.outsider).search_count(
                [("request_id", "=", self.request.id)]
            )
        )
        self.assertTrue(
            Log.with_user(self.follower).search_count(
                [("request_id", "=", self.request.id)]
            )
        )

    def test_get_assets_js_empty_bundle(self):
        response = self.url_open("/sign_oca/get_assets.js", allow_redirects=False)
        self.assertEqual(response.status_code, 200)
        self.assertIn("javascript", response.headers["Content-Type"])

    def test_template_role_listed_once(self):
        template = self.env["sign.oca.template"].create(
            {"data": self.data, "name": "Template", "role_ids": [(0, 0, {"role_id": self.role.id})]}
        )
        with mute_logger("odoo.sql_db"), self.assertRaises(IntegrityError):
            with self.cr.savepoint():
                template.write({"role_ids": [(0, 0, {"role_id": self.role.id})]})
                self.env.flush_all()

    # Write access of the sign users: their drafts only.

    def test_sent_signer_not_writable(self):
        """A sign user who follows a sent request does not change its signers:
        the partner (to sign in their place), the signing order, nor deletes
        them."""
        signer = self.signer.with_user(self.follower)
        for vals in (
            {"partner_id": self.follower.partner_id.id},
            {"sequence": 1},
            {"sequence_policy": "any"},
            {"signed_on": "2026-01-01 00:00:00"},
        ):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                signer.write(vals)
        with self.assertRaises(AccessError):
            signer.unlink()
        with self.assertRaises(AccessError):
            self.env["sign.oca.request.signer"].with_user(self.follower).create(
                {
                    "request_id": self.request.id,
                    "partner_id": self.follower.partner_id.id,
                    "role_id": self.role.id,
                }
            )
        self.assertEqual(self.signer.partner_id, self.signer_partner)

    def test_signed_request_not_writable(self):
        self._portal_sign(self.signer, self._items(self.signer))
        self.assertEqual(self.request.state, "2_signed")
        sign_request = self.request.with_user(self.follower)
        for vals in (
            {"data": self.data},
            {"state": "0_sent"},
            {"signatory_data": {}},
            {"name": "Renamed"},
        ):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                sign_request.write(vals)
        with self.assertRaises(AccessError):
            sign_request.signer_ids.write({"signature_hash": "forged"})

    def test_other_user_draft_not_writable(self):
        draft = self.env["sign.oca.request"].with_user(self.follower).create(
            {
                "data": self.data,
                "name": "Draft",
                "signer_ids": [
                    (0, 0, {"partner_id": self.signer_partner.id, "role_id": self.role.id})
                ],
            }
        )
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            draft.with_user(self.outsider).write({"name": "Taken"})
        with self.assertRaises(AccessError):
            draft.signer_ids.with_user(self.outsider).write(
                {"partner_id": self.outsider.partner_id.id}
            )
        with self.assertRaises(AccessError):
            draft.with_user(self.outsider).cancel()

    def test_sign_user_draft_flow(self):
        """A sign user edits, sends and cancels their own request."""
        Request = self.env["sign.oca.request"].with_user(self.outsider)
        draft = Request.create(
            {
                "data": self.data,
                "name": "Draft",
                "signer_ids": [
                    (0, 0, {"partner_id": self.follower.partner_id.id, "role_id": self.role.id})
                ],
            }
        )
        draft.signer_ids.write({"partner_id": self.signer_partner.id, "sequence": 5})
        draft.add_item(
            {
                "field_id": self.env.ref("sign_oca.sign_field_name").id,
                "role_id": self.role.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 30,
                "height": 10,
            }
        )
        draft.write({"name": "Contract"})
        extra = self.env["sign.oca.request.signer"].with_user(self.outsider).create(
            {
                "request_id": draft.id,
                "partner_id": self.follower.partner_id.id,
                "role_id": self.env.ref("sign_oca.sign_role_employee").id,
                "sequence": 5,
            }
        )
        extra.unlink()
        draft.action_send()
        self.assertEqual(draft.state, "0_sent")
        draft.message_post(body="Reminder sent by phone")
        draft.cancel()
        self.assertEqual(draft.state, "3_cancel")
        cancel = self.env["sign.oca.request.log"].search(
            [("request_id", "=", draft.id), ("action", "=", "cancel")]
        )
        self.assertEqual(cancel.uid, self.outsider)

    def test_follower_does_not_cancel(self):
        """Following a request is reading it: the follower does not cancel it."""
        with self.assertRaises(AccessError):
            self.request.with_user(self.follower).cancel()
        self.assertEqual(self.request.state, "0_sent")

    def test_sender_cancels_sent_request(self):
        sign_request = self._create_sent_request(
            self.signer_partner, sender=self.outsider
        )
        sign_request.with_user(self.outsider).cancel()
        self.assertEqual(sign_request.state, "3_cancel")

    def test_outsider_cannot_cancel(self):
        with self.assertRaises(AccessError):
            self.request.with_user(self.outsider).cancel()
        self.assertEqual(self.request.state, "0_sent")

    def test_signer_signs_from_backend(self):
        """A signer who cannot edit the request still signs it."""
        sign_request = self._create_sent_request(self.signer_user.partner_id)
        signer = sign_request.signer_ids.with_user(self.signer_user)
        self.env.invalidate_all()
        signer.action_sign(self._items(signer))
        self.assertTrue(sign_request.signer_ids.signed_on)
        self.assertEqual(sign_request.state, "2_signed")
        with self.assertRaises(AccessError):
            signer.write({"signature_hash": "forged"})

    def test_items_not_a_dict(self):
        for items in (["value"], "value", {"1": "value"}):
            with self.subTest(items=items), self.assertRaises(ValidationError):
                self.signer.sudo().action_sign(
                    items, access_token=self.signer.sudo().access_token
                )
        self.assertFalse(self.signer.signed_on)

    def test_invitation_message_same_for_each_turn(self):
        """A message given as text is kept as the stored message for the first
        signers as for the next ones."""
        sign_request = self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Message",
                "signer_ids": [
                    (0, 0, {"partner_id": partner.id, "role_id": role.id, "sequence": seq})
                    for partner, role, seq in (
                        (self.signer_partner, self.role, 10),
                        (
                            self.signer_user.partner_id,
                            self.env.ref("sign_oca.sign_role_employee"),
                            20,
                        ),
                    )
                ],
            }
        )
        sign_request.action_send(message="<b>Bold</b> & <i>more</i>")
        first, second = sign_request.signer_ids.sorted("sequence")
        first.sudo().action_sign({}, access_token=first.sudo().access_token)
        first_body = self._invitation(first.sudo()).body
        second_body = self._invitation(second.sudo()).body
        self.assertIn("<b>Bold</b>", first_body)
        self.assertIn("<b>Bold</b>", second_body)

    # Logs

    def test_refused_access_logged_from_new_cursor(self):
        """The refusal of a backend signature is logged from another cursor, as
        the refusal rolls back the transaction of the request."""
        signer = self.signer.with_user(self.follower)
        Signer = type(signer)
        with (
            patch.object(Signer, "_get_http_user", lambda self_: self.follower),
            patch.object(
                Signer,
                "_log_refused_access",
                autospec=True,
                side_effect=Signer._log_refused_access,
            ) as log_refused,
            self.assertRaises(AccessError),
        ):
            signer.action_sign(
                self._items(self.signer), access_token=self.signer.sudo().access_token
            )
        log_refused.assert_called_once()
        # The log of the other cursor is rolled back with the savepoint of
        # assertRaises in a test: log again outside of it to read it.
        signer._log_refused_access()
        refused = self._logs("refuse")
        self.assertEqual(len(refused), 1)
        self.assertEqual(refused.uid, self.follower)
        self.assertEqual(refused.partner_id, self.follower.partner_id)
        self.assertEqual(refused.signer_id, self.signer)

    def test_view_log_without_valid_token(self):
        """A token that is not the signer's does not log the view in the
        signer's name."""
        self.env.invalidate_all()
        self.signer.with_user(self.follower).get_info(access_token="not-the-token")
        view = self._logs("view")
        self.assertEqual(view.partner_id, self.follower.partner_id)
        self.assertFalse(view.sudo().access_token)
        view.unlink()
        self.signer.sudo().get_info(access_token=self.signer.sudo().access_token)
        view = self._logs("view")
        self.assertEqual(view.partner_id, self.signer_partner)

    def test_certificate_without_refused_access(self):
        """A link opened by a logged-in colleague, an image in a page for
        instance, is logged but not printed on the certificate."""
        self.authenticate("sign_outsider", "sign_outsider")
        response = self.url_open(
            f"/sign_oca/content/{self.signer.id}/{self.signer.sudo().access_token}"
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self._logs("refuse").partner_id, self.outsider.partner_id)
        self.authenticate(None, None)
        self._portal_sign(self.signer, self._items(self.signer))
        html = self.env["ir.actions.report"]._render_qweb_html(
            "sign_oca.report_signature_certificate", self.request.ids
        )[0].decode()
        self.assertIn(self.signer_partner.name, html)
        self.assertNotIn(self.outsider.name, html)

    # Sign managers

    def _draft(self, user):
        return self.env["sign.oca.request"].with_user(user).create(
            {
                "data": self.data,
                "name": "Draft",
                "signer_ids": [
                    (0, 0, {"partner_id": self.signer_partner.id, "role_id": self.role.id})
                ],
            }
        )

    def test_manager_edits_all_drafts(self):
        draft = self._draft(self.follower).with_user(self.manager)
        self.env.invalidate_all()
        draft.write({"name": "Edited by HR"})
        draft.signer_ids.write({"partner_id": self.signer_user.partner_id.id})
        extra = self.env["sign.oca.request.signer"].with_user(self.manager).create(
            {
                "request_id": draft.id,
                "partner_id": self.signer_partner.id,
                "role_id": self.env.ref("sign_oca.sign_role_employee").id,
            }
        )
        extra.unlink()
        self.assertEqual(draft.sudo().name, "Edited by HR")

    def test_manager_does_not_change_completed_request(self):
        self._portal_sign(self.signer, self._items(self.signer))
        self.assertEqual(self.request.state, "2_signed")
        sign_request = self.request.with_user(self.manager)
        for vals in (
            {"data": self.data},
            {"signatory_data": {}},
            {"state": "0_sent"},
            {"name": "Renamed"},
        ):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                sign_request.write(vals)
        signer = self.signer.with_user(self.manager)
        for vals in (
            {"partner_id": self.manager.partner_id.id},
            {"sequence": 1},
            {"signature_hash": "forged"},
        ):
            with self.subTest(vals=vals), self.assertRaises(AccessError):
                signer.write(vals)
        with self.assertRaises(AccessError):
            signer.unlink()

    def test_manager_cancels_and_sends_again(self):
        """An HR manager cancels a request sent by somebody else and sends it
        again as a new request: the chatter says who did it."""
        sign_request = self.request.with_user(self.manager)
        self.env.invalidate_all()
        sign_request.cancel()
        self.assertEqual(self.request.state, "3_cancel")
        # The tracking of the state, written when the transaction is
        # committed, is in the manager's name.
        self.env.cr.flush()
        self.assertTrue(
            self.request.message_ids.filtered(
                lambda m: m.author_id == self.manager.partner_id
            )
        )
        cancel = self._logs("cancel")
        self.assertEqual(cancel.uid, self.manager)
        new_request = sign_request.copy()
        self.assertEqual(new_request.state, "1_draft")
        new_request.action_send()
        self.assertEqual(new_request.state, "0_sent")
        note = new_request.sudo().message_ids.filtered(
            lambda m: m.author_id == self.manager.partner_id
            and self.signer_partner.name in (m.body or "")
        )
        self.assertTrue(note)
        self.assertTrue(self._invitation(new_request.signer_ids.sudo()))

    def test_manager_archives_sent_request(self):
        sign_request = self.request.with_user(self.manager)
        self.env.invalidate_all()
        sign_request.action_archive()
        self.assertFalse(self.request.active)
        sign_request.action_unarchive()
        self.assertTrue(self.request.active)
        with self.assertRaises(AccessError):
            sign_request.write({"active": False})
        with self.assertRaises(AccessError):
            self.request.with_user(self.follower).action_archive()
        self.assertTrue(self.request.active)

    def test_followers_added_to_sent_request(self):
        """The sender and the sign managers add followers to a sent request;
        its followers and the other sign users do not."""
        self.env.invalidate_all()
        with self.assertRaises(AccessError):
            self.request.with_user(self.outsider).message_subscribe(
                partner_ids=self.outsider.partner_id.ids + self.signer_partner.ids
            )
        with self.assertRaises(AccessError):
            self.request.with_user(self.follower).message_subscribe(
                partner_ids=self.signer_user.partner_id.ids
            )
        sent = self._create_sent_request(self.signer_partner, sender=self.outsider)
        sent.with_user(self.outsider).message_subscribe(
            partner_ids=self.signer_user.partner_id.ids
        )
        self.request.with_user(self.manager).message_subscribe(
            partner_ids=self.outsider.partner_id.ids
        )
        self.assertIn(self.signer_user.partner_id, sent.message_partner_ids)
        self.assertIn(self.outsider.partner_id, self.request.message_partner_ids)
        # A signer who reads the request does not open it to other people.
        signer_request = self._create_sent_request(self.signer_user.partner_id)
        with self.assertRaises(AccessError):
            signer_request.with_user(self.signer_user).message_subscribe(
                partner_ids=self.outsider.partner_id.ids
            )

    # Internal users without sign rights

    def _rpc_sign(self, signer, items, **kwargs):
        with mute_logger("odoo.http"):
            return self.url_open(
                "/web/dataset/call_kw/sign.oca.request.signer/action_sign",
                data=json.dumps(
                    {
                        "params": {
                            "model": "sign.oca.request.signer",
                            "method": "action_sign",
                            "args": [[signer.id], items],
                            "kwargs": kwargs,
                        }
                    }
                ),
                headers={"Content-Type": "application/json"},
            ).json()

    def test_employee_signs_own_line_only(self):
        """An internal user without sign rights signs their own signer line
        from the backend, and no other line, of their request or another."""
        sign_request = self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Two signers",
                "signer_ids": [
                    (0, 0, {"partner_id": partner.id, "role_id": role.id})
                    for partner, role in (
                        (self.signer_user.partner_id, self.role),
                        (self.signer_partner, self.env.ref("sign_oca.sign_role_employee")),
                    )
                ],
            }
        )
        sign_request.action_send()
        own = sign_request.signer_ids.filtered(
            lambda s: s.partner_id == self.signer_user.partner_id
        )
        other = sign_request.signer_ids - own
        self.authenticate("sign_employee", "sign_employee")
        for signer in (other, self.signer):
            with self.subTest(signer=signer.partner_id.name):
                self.assertIn("error", self._rpc_sign(signer, {}))
                self.assertIn(
                    "error",
                    self._rpc_sign(signer, {}, access_token="not-the-token"),
                )
        self.assertIn("result", self._rpc_sign(own, {}))
        self.env.invalidate_all()
        self.assertTrue(own.signed_on)
        self.assertFalse(other.signed_on)
        self.assertFalse(self.signer.signed_on)

    # Following a request is reading it

    def test_self_follower_gains_nothing(self):
        """A signer who reads a request and follows it on their own still only
        reads it: no cancel, no other follower, no edit of a draft."""
        for user in (self.signer_user, self.outsider):
            with self.subTest(user=user.login):
                sent = self._create_sent_request(user.partner_id)
                draft = self.env["sign.oca.request"].create(
                    {
                        "data": self.data,
                        "name": "Draft",
                        "signer_ids": [
                            (0, 0, {"partner_id": user.partner_id.id, "role_id": self.role.id})
                        ],
                    }
                )
                self.env.invalidate_all()
                for sign_request in (sent, draft):
                    as_user = sign_request.with_user(user)
                    self.assertTrue(
                        as_user.message_subscribe(partner_ids=user.partner_id.ids)
                    )
                    self.assertIn(user.partner_id, sign_request.message_partner_ids)
                    self.env.invalidate_all()
                    with self.assertRaises(AccessError):
                        as_user.cancel()
                    with self.assertRaises(AccessError):
                        as_user.message_subscribe(
                            partner_ids=self.manager.partner_id.ids
                        )
                with self.assertRaises(AccessError):
                    draft.with_user(user).write({"name": "Taken"})
                with self.assertRaises(AccessError):
                    draft.signer_ids.with_user(user).write(
                        {"partner_id": self.manager.partner_id.id}
                    )
                self.assertEqual(sent.state, "0_sent")
                self.assertEqual(draft.state, "1_draft")

    # A signed request is not cancelled

    def test_signed_request_not_cancelled(self):
        sign_request = self._create_sent_request(
            self.signer_partner, sender=self.outsider
        )
        signer = sign_request.signer_ids
        self._portal_sign(signer, self._items(signer))
        self.assertEqual(sign_request.state, "2_signed")
        admin = self.env.ref("base.user_admin")
        self.assertTrue(admin.has_group("sign_oca.sign_oca_group_admin"))
        for user in (self.manager, self.outsider, admin):
            with self.subTest(user=user.login), self.assertRaises(UserError):
                sign_request.with_user(user).cancel()
        self.assertEqual(sign_request.state, "2_signed")

    # The fields of the sign flow

    def test_flow_fields_not_written_directly(self):
        draft = self._draft(self.outsider)
        draft_admin = draft.with_user(self.env.ref("base.user_admin"))
        for sign_request in (draft, draft_admin):
            with self.subTest(user=sign_request.env.user.login):
                for vals in ({"state": "2_signed"}, {"current_hash": "x"}):
                    with self.assertRaises(AccessError):
                        sign_request.write(vals)
                with self.assertRaises(AccessError):
                    sign_request.signer_ids.write({"signed_on": "2026-01-01 00:00:00"})
                with self.assertRaises(AccessError):
                    sign_request.signer_ids.write({"signature_hash": "x"})
        # The document and the fields of a draft are still set by its sender.
        draft.write({"data": self.data, "signatory_data": {}})
        self.assertEqual(draft.state, "1_draft")

    def test_flow_fields_not_created(self):
        Request = self.env["sign.oca.request"].with_user(self.outsider)
        vals = {
            "data": self.data,
            "name": "Created signed",
            "signer_ids": [
                (0, 0, {"partner_id": self.signer_partner.id, "role_id": self.role.id})
            ],
        }
        with self.assertRaises(AccessError):
            Request.create(dict(vals, state="2_signed"))
        with self.assertRaises(AccessError):
            Request.with_context(default_state="2_signed").create(vals)
        draft = Request.create(vals)
        Signer = self.env["sign.oca.request.signer"].with_user(self.outsider)
        signer_vals = {
            "request_id": draft.id,
            "partner_id": self.signer_partner.id,
            "role_id": self.role.id,
        }
        with self.assertRaises(AccessError):
            Signer.create(dict(signer_vals, signed_on="2026-01-01 00:00:00"))
        with self.assertRaises(AccessError):
            Signer.with_context(default_signature_hash="x").create(signer_vals)
        with self.assertRaises(AccessError):
            Request.create(
                dict(
                    vals,
                    signer_ids=[
                        (
                            0,
                            0,
                            dict(
                                vals["signer_ids"][0][2],
                                signed_on="2026-01-01 00:00:00",
                            ),
                        )
                    ],
                )
            )

    def test_copy_of_partly_signed_request(self):
        """Cancelled and copied, a partly signed request is signed again by all
        its signers."""
        sign_request = self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Two signers",
                "signer_ids": [
                    (0, 0, {"partner_id": partner.id, "role_id": role.id, "sequence": seq})
                    for partner, role, seq in (
                        (self.signer_partner, self.role, 10),
                        (
                            self.signer_user.partner_id,
                            self.env.ref("sign_oca.sign_role_employee"),
                            20,
                        ),
                    )
                ],
            }
        )
        sign_request.action_send()
        first = sign_request.signer_ids.sorted("sequence")[0]
        first.sudo().action_sign({}, access_token=first.sudo().access_token)
        self.assertTrue(first.signed_on)
        sign_request.cancel()
        new_request = sign_request.copy()
        for signer in new_request.signer_ids:
            self.assertFalse(signer.signed_on)
            self.assertFalse(signer.signature_hash)
            self.assertFalse(signer.inalterable_hash)
        new_request.action_send()
        new_first = new_request.signer_ids.sorted("sequence")[0]
        new_second = new_request.signer_ids - new_first
        self.assertTrue(self._invitation(new_first.sudo()))
        self.assertFalse(self._invitation(new_second.sudo()))
        new_first.sudo().action_sign({}, access_token=new_first.sudo().access_token)
        self.assertTrue(self._invitation(new_second.sudo()))
        new_second.with_user(self.signer_user).action_sign({})
        self.assertEqual(new_request.state, "2_signed")
