import base64
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tools import misc, mute_logger

from odoo.addons.mail.models import mail_render_mixin
from odoo.addons.sign_oca.tests.common import SignOcaSeatMixin

EMPLOYEE_EXPRESSION = '{{object.employee_id.work_contact_id.id}}'


@tagged('post_install', '-at_install')
class TestSignRoleExpression(SignOcaSeatMixin, TransactionCase):
    """#211: with the restricted template rendering on, the signer of a sign role is computed for a sender who
    is not a mail template editor when its expression is one of the fixed expressions of the allow list
    (mail_allowed_qweb_expressions): rendered field by field, without eval. Any other expression still needs a
    mail template editor, whoever wrote the role."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.config_parameter'].sudo().set_bool('mail.restrict.template.rendering', True)
        with misc.file_open('sign_oca/tests/empty.pdf', 'rb') as pdf:
            cls.data = base64.b64encode(pdf.read()).decode()
        Users = cls.env['res.users'].with_context(no_reset_password=True)
        sign_user = cls.env.ref('sign_oca.sign_oca_group_user')
        doc_user = cls.env.ref('wepeace_documents.group_documents_user')
        hr_user = cls.env.ref('hr.group_hr_user')
        cls.sender = Users.create({
            'name': 'HR officer', 'login': 'wp_role_hr', 'password': 'wp_role_hr', 'email': 'hr@example.com',
            'group_ids': [Command.set((sign_user | doc_user | hr_user).ids)]})
        cls.sign_manager = Users.create({
            'name': 'Sign manager', 'login': 'wp_role_mgr', 'password': 'wp_role_mgr',
            'group_ids': [Command.set((cls.env.ref('sign_oca.sign_oca_group_manager') | doc_user).ids)]})
        cls.sign_admin = Users.create({
            'name': 'Sign administrator', 'login': 'wp_role_adm', 'password': 'wp_role_adm',
            'email': 'adm@example.com',
            'group_ids': [Command.set((cls.env.ref('sign_oca.sign_oca_group_admin') | doc_user | hr_user).ids)]})
        cls.user_a = Users.create({
            'name': 'Employee A', 'login': 'wp_role_a', 'password': 'wp_role_a',
            'group_ids': [Command.set((cls.env.ref('base.group_user') | doc_user).ids)]})
        cls.user_a.partner_id.parent_id = cls.env.company.partner_id
        cls.employee_a = cls.env['hr.employee'].create({'name': 'Employee A', 'user_id': cls.user_a.id})
        cls.employee_a.work_contact_id = cls.user_a.partner_id
        cls.version = cls.employee_a.version_id
        cls.version.write({'contract_date_start': '2027-03-01', 'contract_date_end': '2028-02-28'})
        cls.type_labor = cls.env.ref('wepeace_documents.document_type_labor')
        cls.type_labor.default_folder_id = cls.env['wepeace.document.folder'].create({'name': 'Labor files'})
        Role = cls.env['sign.oca.role']
        cls.role_employee = Role.create({
            'name': 'Employee', 'partner_selection_policy': 'expression', 'expression_partner': EMPLOYEE_EXPRESSION})
        cls.role_contact = Role.create({
            'name': 'Contact', 'partner_selection_policy': 'expression', 'expression_partner': '{{object.id}}'})
        cls.role_parent = Role.create({
            'name': 'Parent', 'partner_selection_policy': 'expression', 'expression_partner': '{{object.parent_id.id}}'})
        cls.role_plain = Role.create({'name': 'Plain', 'partner_selection_policy': 'empty'})
        cls.template = cls._template('hr.version', cls.role_employee)
        cls.non_editors = cls.sender | cls.sign_admin

    @classmethod
    def _template(cls, model, role):
        template = cls.env['sign.oca.template'].create({
            'name': f'Template {model}', 'data': cls.data, 'model_id': cls.env['ir.model']._get_id(model),
            'wepeace_document_type_id': cls.type_labor.id})
        cls.env['sign.oca.template.item'].create({
            'template_id': template.id, 'field_id': cls.env.ref('sign_oca.sign_field_name').id,
            'role_id': role.id, 'page': 1, 'position_x': 10, 'position_y': 10, 'width': 40, 'height': 5})
        return template

    def _langs(self):
        return self.env['res.lang'].search([('code', 'in', ('en_US', 'ko_KR'))]).mapped('code')

    def _generate(self, user, template, records, lang='en_US'):
        env = self.env(user=user, context=dict(
            self.env.context, lang=lang, model=records._name, active_ids=records.ids, default_model=records._name))
        return env['sign.oca.template.generate.multi'].create({'template_id': template.id}).generate()

    def _role(self, expression, user=None):
        Role = self.env['sign.oca.role'].with_user(user) if user else self.env['sign.oca.role']
        return Role.create({'name': 'Role', 'partner_selection_policy': 'expression', 'expression_partner': expression})

    # ------------------------------------------------------------ the fix

    def test_sender_not_template_editor(self):
        self.assertFalse(self.sender.has_group('mail.group_mail_template_editor'))
        for lang in self._langs():
            with self.subTest(lang=lang):
                self.sender.lang = lang
                self.env.invalidate_all()
                action = self._generate(self.sender, self.template, self.version, lang)
                sign_request = self.env['sign.oca.request'].search(action['domain'])
                self.assertEqual(len(sign_request), 1)
                self.assertEqual(sign_request.state, '0_sent')
                self.assertEqual(sign_request.signer_ids.partner_id, self.user_a.partner_id)
                self.assertEqual(sign_request.record_ref, self.version)
                self.assertEqual(str(sign_request.wepeace_date_start), '2027-03-01')
                self.assertEqual(str(sign_request.wepeace_date_end), '2028-02-28')

    def test_contact_signer_not_template_editor(self):
        contact = self.env['res.partner'].create({'name': 'Customer signer', 'email': 'c@example.com'})
        role_spaced = self._role('{{ object.id }}')
        self.env.invalidate_all()
        for role in (self.role_contact, role_spaced):
            with self.subTest(expression=role.expression_partner):
                self.assertEqual(role.with_user(self.sender)._get_partner_from_record(contact.with_user(self.sender)),
                                 contact.id)
        template = self._template('res.partner', self.role_contact)
        vals = template.with_user(self.sender)._prepare_sign_oca_request_vals_from_record(contact.with_user(self.sender))
        self.assertEqual([signer[2]['partner_id'] for signer in vals['signer_ids']], [contact.id])
        spaced = self._role('{{ object.employee_id.work_contact_id.id }}')
        self.assertEqual(spaced.with_user(self.sender)._get_partner_from_record(self.version.with_user(self.sender)),
                         self.user_a.partner_id.id)

    def test_allowed_expressions_rendered_without_eval(self):
        """the allowed expressions are read field by field, the same for editors and non editors"""
        contact = self.env['res.partner'].create({'name': 'Customer signer'})
        forbidden = AssertionError('an allowed expression is not evaluated')
        with patch('odoo.addons.mail.models.mail_render_mixin.render_inline_template', side_effect=forbidden):
            for user in (self.sender, self.sign_admin, self.env.ref('base.user_admin')):
                with self.subTest(user=user.login):
                    self.env.invalidate_all()
                    self.assertEqual(
                        self.role_employee.with_user(user)._get_partner_from_record(self.version.with_user(user)),
                        self.user_a.partner_id.id)
                    self.assertEqual(
                        self.role_contact.with_user(user)._get_partner_from_record(contact.with_user(user)),
                        contact.id)

    def test_other_expressions_still_restricted(self):
        """only the fixed expressions are allowed, on their model only"""
        contact = self.env['res.partner'].create({'name': 'Child', 'parent_id': self.env.company.partner_id.id})
        cases = [
            (self.role_parent, contact),
            (self._role('{{object.employee_id.work_contact_id}}'), self.version),
            (self._role('{{object.employee_id.work_contact_id.id or 1}}'), self.version),
            (self._role('{{object.__class__.__name__}}'), self.version),
            (self._role(EMPLOYEE_EXPRESSION), contact),
            (self._role('{{object.id}}'), self.version),
        ]
        for user in self.non_editors:
            for role, record in cases:
                with self.subTest(user=user.login, expression=role.expression_partner, model=record._name):
                    with self.assertRaises(AccessError):
                        role.with_user(user)._get_partner_from_record(record.with_user(user))
        # the same sender may not render the forbidden ones elsewhere, nor write them into a mail template
        Render = self.env['mail.render.mixin'].with_user(self.sender)
        with self.assertRaises(AccessError):
            Render._render_template('{{object.parent_id.id}}', 'res.partner', contact.ids)
        with self.assertRaises(AccessError):
            Render.with_context(bypass_restricted_rendering=True)._render_template(
                '{{object.parent_id.id}}', 'res.partner', contact.ids)
        with self.assertRaises(AccessError):
            self.env['mail.template'].with_user(self.sender).create({
                'name': 'Sensitive', 'model_id': self.env['ir.model']._get_id('res.partner'),
                'subject': '{{object.parent_id.id}}'})

    def test_sign_administrator_cannot_run_code(self):
        """a sign administrator who is not a mail template editor writes a role whose expression runs code: it is
        refused before any evaluation, for that administrator and for any sender"""
        system = self.env.ref('base.group_system')
        self.assertFalse(self.sign_admin.has_group('mail.group_mail_template_editor'))
        escalate = ("{{object.env.user.sudo().write({'group_ids': [(4, %d)]}) or object.employee_id.work_contact_id.id}}"
                    % system.id)
        cursor = "{{object.env.cr.execute('select 1') or object.employee_id.work_contact_id.id}}"
        watch = patch.object(mail_render_mixin, 'render_inline_template', wraps=mail_render_mixin.render_inline_template)
        with watch as render:
            self._refuse_code(escalate, cursor)
        # the mock lives outside the rolled back savepoints: the expressions were never evaluated
        self.assertEqual(render.call_count, 0)
        self.assertFalse(self.sign_admin.has_group('base.group_system'))
        self.assertFalse(self.sender.has_group('base.group_system'))

    def _refuse_code(self, *expressions):
        for expression in expressions:
            role = self._role(expression, user=self.sign_admin)
            template = self._template('hr.version', role)
            for user in self.non_editors:
                with self.subTest(user=user.login, expression=expression):
                    with self.assertRaises(AccessError):
                        role.with_user(user)._get_partner_from_record(self.version.with_user(user))
                    with self.assertRaises(AccessError):
                        self._generate(user, template, self.version)
                    self.assertFalse(user.has_group('base.group_system'))
            self.assertFalse(self.env['sign.oca.request'].search([('template_id', '=', template.id)]))

    def test_result_not_partner_id(self):
        role = self._role('{{object.name}}')
        with self.assertRaises(ValueError):
            role.with_user(self.sender)._get_partner_from_record(self.user_a.partner_id.with_user(self.sender))

    def test_admin_and_policies_unchanged(self):
        admin = self.env.ref('base.user_admin')
        self.assertEqual(self.role_parent.with_user(admin)._get_partner_from_record(self.user_a.partner_id),
                         self.env.company.partner_id.id)
        lonely = self.env['res.partner'].create({'name': 'No parent'})
        self.assertFalse(self.role_parent.with_user(admin)._get_partner_from_record(lonely))
        default = self.env['sign.oca.role'].create({
            'name': 'Default', 'partner_selection_policy': 'default', 'default_partner_id': self.user_a.partner_id.id})
        self.assertEqual(default.with_user(self.sender)._get_partner_from_record(self.version),
                         self.user_a.partner_id.id)
        self.assertFalse(self.role_plain.with_user(self.sender)._get_partner_from_record(self.version))
        self.assertFalse(self.role_employee.with_user(self.sender)._get_partner_from_record(False))

    # ------------------------------------------------------------ who writes the roles

    def test_role_expression_written_by_sign_administrators_only(self):
        for user in (self.sender, self.sign_manager):
            Role = self.env['sign.oca.role'].with_user(user)
            role = self.role_employee.with_user(user)
            with self.subTest(user=user.login):
                with self.assertRaises(AccessError):
                    role.write({'expression_partner': '{{object.create_uid.partner_id.id}}'})
                with self.assertRaises(AccessError):
                    role.write({'partner_selection_policy': 'default'})
                with self.assertRaises(AccessError):
                    self.role_plain.with_user(user).write({
                        'partner_selection_policy': 'expression', 'expression_partner': '{{object.id}}'})
                with self.assertRaises(AccessError):
                    Role.create({'name': 'Mine', 'partner_selection_policy': 'expression',
                                 'expression_partner': '{{object.id}}'})
                with self.assertRaises(AccessError):
                    role.web_save({'expression_partner': '{{object.id}}'}, {})
                with self.assertRaises(AccessError):
                    Role.web_save({'name': 'Mine', 'partner_selection_policy': 'expression',
                                   'expression_partner': '{{object.id}}'}, {})
                with mute_logger('odoo.sql_db', 'odoo.models'):
                    result = Role.load(['.id', 'expression_partner'], [[str(self.role_employee.id), '{{object.id}}']])
                    self.assertFalse(result['ids'])
                    result = Role.load(['name', 'partner_selection_policy', 'expression_partner'],
                                       [['Mine', 'expression', '{{object.id}}']])
                    self.assertFalse(result['ids'])
        self.assertEqual(self.role_employee.expression_partner, EMPLOYEE_EXPRESSION)
        self.assertEqual(self.role_employee.partner_selection_policy, 'expression')
        self.assertEqual(self.role_plain.partner_selection_policy, 'empty')
        self.assertFalse(self.env['sign.oca.role'].search([('name', '=', 'Mine')]))

    def test_template_roles_written_by_sign_administrators_only(self):
        """a sender cannot point a role at another place of a template"""
        template = self.template.with_user(self.sender)
        item = template.item_ids
        with self.assertRaises(AccessError):
            item.write({'role_id': self.role_parent.id})
        with self.assertRaises(AccessError):
            template.set_item_data(item.id, {'role_id': self.role_parent.id})
        with self.assertRaises(AccessError):
            template.write({'item_ids': [Command.update(item.id, {'role_id': self.role_parent.id})]})
        with self.assertRaises(AccessError):
            template.write({'model_id': self.env['ir.model']._get_id('res.partner')})
        with self.assertRaises(AccessError):
            template.add_item({'field_id': self.env.ref('sign_oca.sign_field_name').id,
                               'role_id': self.role_parent.id, 'page': 1})
        with self.assertRaises(AccessError):
            self.env['sign.oca.template'].with_user(self.sender).create({'name': 'Mine', 'data': self.data})
        self.assertEqual(self.template.item_ids.role_id, self.role_employee)

    # ------------------------------------------------------------ rendered as the sender

    def test_rendered_on_records_the_sender_reads(self):
        # a model the sender does not read
        no_hr = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'No HR', 'login': 'wp_role_nohr', 'password': 'wp_role_nohr',
            'group_ids': [Command.set((self.env.ref('sign_oca.sign_oca_group_user')
                                       | self.env.ref('wepeace_documents.group_documents_user')).ids)]})
        with self.assertRaises(AccessError):
            self._generate(no_hr, self.template, self.version)
        with self.assertRaises(AccessError):
            self.role_employee.with_user(no_hr)._get_partner_from_record(self.version.with_user(no_hr))
        # an employment contract of another company, which a record rule hides from the sender
        other_company = self.env['res.company'].create({'name': 'Other company'})
        other_user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Other employee', 'login': 'wp_role_other', 'password': 'wp_role_other',
            'company_id': other_company.id, 'company_ids': [Command.set(other_company.ids)],
            'group_ids': [Command.set(self.env.ref('base.group_user').ids)]})
        other_employee = self.env['hr.employee'].with_company(other_company).create({
            'name': 'Other employee', 'user_id': other_user.id, 'company_id': other_company.id})
        hidden = self.env['hr.version'].browse(other_employee.version_id.id)
        self.assertTrue(hidden)
        self.assertFalse(hidden.with_user(self.sender).has_access('read'))
        with self.assertRaises(AccessError):
            self._generate(self.sender, self.template, hidden)
        with self.assertRaises(AccessError):
            self._generate(self.sender, self.template, self.version | hidden)
        with self.assertRaises(AccessError):
            self.role_employee.with_user(self.sender)._get_partner_from_record(hidden.with_user(self.sender))
        self.assertEqual(self.env['sign.oca.request'].search_count([('template_id', '=', self.template.id)]), 0)

    def test_records_the_sender_cannot_read_refused(self):
        """object.id reads no field: the record a request is made from is checked first, all or nothing"""
        other_company = self.env['res.company'].create({'name': 'Other company'})
        hidden = self.env['res.partner'].create(
            {'name': 'Hidden signer', 'email': 'hidden@example.com', 'company_id': other_company.id})
        hidden = self.env['res.partner'].browse(hidden.id)
        self.assertFalse(hidden.with_user(self.sender).has_access('read'))
        missing = self.env['res.partner'].browse(self.env['res.partner'].search([], order='id desc', limit=1).id + 1000)
        shown = self.env['res.partner'].create({'name': 'Shown signer', 'email': 'shown@example.com'})
        template = self._template('res.partner', self.role_contact)
        Request = self.env['sign.oca.request']
        before = Request.search_count([])
        for records in (hidden, missing, shown | hidden, shown | missing):
            with self.subTest(ids=records.ids):
                self.env.invalidate_all()
                with self.assertRaises((AccessError, MissingError)):
                    self._generate(self.sender, template, records)
                with self.assertRaises((AccessError, MissingError)):
                    template.with_user(self.sender)._prepare_sign_oca_request_vals_from_record(
                        records[-1].with_user(self.sender))
        self.assertEqual(Request.search_count([]), before)
        self.assertFalse(Request.search([('template_id', '=', template.id)]))
        # the signer line of a draft computes from the record of the request too
        for record in (hidden, missing):
            with self.subTest(signer_line=record.id), self.assertRaises((AccessError, MissingError)):
                self.role_contact.with_user(self.sender)._get_partner_from_record(record.with_user(self.sender))

    # ------------------------------------------------------------ contract dates of the request

    def test_contract_dates_only_from_a_contract_the_user_reads(self):
        """a sign user without HR rights points the related record of a draft at any contract: no dates read"""
        no_hr = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'No HR', 'login': 'wp_role_dates', 'password': 'wp_role_dates',
            'group_ids': [Command.set((self.env.ref('sign_oca.sign_oca_group_user')
                                       | self.env.ref('wepeace_documents.group_documents_user')).ids)]})
        self.assertFalse(self.version.with_user(no_hr).has_access('read'))
        ref = f'hr.version,{self.version.id}'
        Request = self.env['sign.oca.request'].with_user(no_hr)
        created = Request.create({'name': 'Peek', 'data': self.data, 'record_ref': ref})
        drafted = Request.create({'name': 'Peek later', 'data': self.data})
        drafted.write({'record_ref': ref})
        missing = Request.create({'name': 'Missing', 'data': self.data, 'record_ref': 'hr.version,999999'})
        for sign_request in created | drafted | missing:
            with self.subTest(request=sign_request.name):
                self.env.invalidate_all()
                self.assertFalse(sign_request.sudo().wepeace_date_start)
                self.assertFalse(sign_request.sudo().wepeace_date_end)
        # the HR officer reads the contract: its dates are copied
        own = self.env['sign.oca.request'].with_user(self.sender).create(
            {'name': 'Mine', 'data': self.data, 'record_ref': ref})
        self.assertEqual(str(own.sudo().wepeace_date_start), '2027-03-01')
        self.assertEqual(str(own.sudo().wepeace_date_end), '2028-02-28')

    def _sign_all(self, sign_request):
        for signer in sign_request.sudo().signer_ids.sorted('sequence'):
            token = signer.access_token
            signer._wepeace_record_consent(token)
            items = {key: dict(val, value='My Name') for key, val in signer.get_info()['items'].items()}
            signer.with_user(self.env.ref('base.public_user')).sudo().action_sign(items, access_token=token)

    def test_contract_dates_kept_through_signature_filing_and_resend(self):
        action = self._generate(self.sender, self.template, self.version)
        sign_request = self.env['sign.oca.request'].search(action['domain'])
        self._sign_all(sign_request)
        self.env.invalidate_all()
        self.assertEqual(sign_request.state, '2_signed')
        self.assertEqual(str(sign_request.wepeace_date_start), '2027-03-01')
        links = self.env['wepeace.document.link'].search(
            [('res_model', '=', 'sign.oca.request'), ('res_id', '=', sign_request.id)])
        self.assertEqual(len(links.document_id), 2)
        for document in links.document_id:
            self.assertEqual(str(document.date_start), '2027-03-01')
            self.assertEqual(str(document.date_end), '2028-02-28')
        # sent again by a sign manager who does not read the contract: its dates are kept on the new request
        other = self.env['sign.oca.request'].search(
            self._generate(self.sender, self.template, self.version)['domain'])
        self.assertFalse(self.version.with_user(self.sign_manager).has_access('read'))
        other.with_user(self.sign_manager).action_wepeace_resend()
        resent = self.env['sign.oca.request'].search([('wepeace_resent_from_id', '=', other.id)])
        self.env.invalidate_all()
        self.assertEqual(str(resent.wepeace_date_start), '2027-03-01')
        self.assertEqual(str(resent.wepeace_date_end), '2028-02-28')
