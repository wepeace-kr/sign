from odoo import http
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.http import request

from odoo.addons.sign_oca.controllers.main import PortalSign
from odoo.addons.wepeace_sign.models.sign_oca_request import REASON_SIZE, wepeace_rules_off

SOURCE_URL_PARAM = 'wepeace_sign.source_url'


class WepeaceSignPortal(PortalSign):
    """The signer's link opens the consent page first; the sign page of sign_oca only once the signer consented,
    and only while the request waits for signatures."""

    def _wepeace_signer(self, signer_id, access_token):
        """The signer of a valid link (as superuser, the token compared in constant time by
        _document_check_access), or None."""
        try:
            return self._document_check_access('sign.oca.request.signer', signer_id, access_token)
        except (AccessError, MissingError):
            return None

    def _wepeace_is_open(self, signer_sudo):
        """The link may still consent, refuse or sign: its user, not signed yet and still to sign (not another signer
        of an 'any' order who signed), the request sent and in time. Refusing also needs the signer's turn
        (_wepeace_may_decline); consenting does not, it is given before the turn comes."""
        sign_request = signer_sudo.request_id
        return signer_sudo._is_token_user_allowed() and not signer_sudo.signed_on \
            and signer_sudo in sign_request._get_pending_signers() \
            and sign_request.state == '0_sent' and not sign_request._wepeace_is_expired()

    def _wepeace_page_values(self, signer_sudo, access_token, **values):
        # sudo: ir.config_parameter - the public address of the source code of this software (AGPL-3 section 13)
        source_url = request.env['ir.config_parameter'].sudo().get_str(SOURCE_URL_PARAM) or ''
        sign_request = signer_sudo.request_id
        return {
            'signer': signer_sudo,
            'doc': sign_request,
            'company': sign_request.company_id,
            'access_token': access_token,
            'decline_url': f'/wepeace_sign/decline/{signer_sudo.id}/{access_token}',
            'can_decline': signer_sudo._wepeace_may_decline(),
            'reason_size': REASON_SIZE,
            'source_url': source_url,
            'intro': request.env._('%s requested your signature.', sign_request.company_id.name),
            **values,
        }

    def _wepeace_render(self, template, signer_sudo, access_token, status=200, **values):
        lang = signer_sudo.partner_id.lang
        if lang and lang in dict(request.env['res.lang'].get_installed()):
            request.update_context(lang=lang)
        return request.render(
            template, self._wepeace_page_values(signer_sudo, access_token, **values), status=status)

    @http.route()
    def get_sign_oca_access(self, signer_id, access_token, **kwargs):
        signer_sudo = None if wepeace_rules_off() else self._wepeace_signer(signer_id, access_token)
        # an invalid link, someone else logged in, or a signature already made: as sign_oca answers
        if not signer_sudo or not signer_sudo._is_token_user_allowed() or signer_sudo.signed_on:
            return super().get_sign_oca_access(signer_id, access_token, **kwargs)
        # no super() below: these pages replace sign_oca's document page on purpose (expired, closed, consent)
        if signer_sudo.request_id._wepeace_is_expired():
            return self._wepeace_render('wepeace_sign.portal_sign_expired', signer_sudo, access_token)
        # closed, or no longer to sign: another signer of the same 'any' order signed
        if not self._wepeace_is_open(signer_sudo):
            return self._wepeace_render('wepeace_sign.portal_sign_closed', signer_sudo, access_token)
        if not signer_sudo._wepeace_has_consent():
            return self._wepeace_render('wepeace_sign.portal_sign_consent', signer_sudo, access_token)
        return super().get_sign_oca_access(signer_id, access_token, **kwargs)

    @http.route(
        ['/wepeace_sign/consent/<int:signer_id>/<string:access_token>'],
        type='http', auth='public', methods=['POST'], website=True)
    def wepeace_sign_consent(self, signer_id, access_token, consent=None, **kwargs):
        signer_sudo = self._wepeace_signer(signer_id, access_token)
        if not signer_sudo:
            return request.redirect('/my')
        document_url = f'/sign_oca/document/{signer_id}/{access_token}'
        if not self._wepeace_is_open(signer_sudo):
            # the document page answers each of these (refused, signed, expired, closed)
            return request.redirect(document_url)
        if not consent:
            return self._wepeace_render(
                'wepeace_sign.portal_sign_consent', signer_sudo, access_token,
                error=request.env._('Tick the electronic signature consent.'))
        signer_sudo._wepeace_record_consent(access_token)
        return request.redirect(document_url)

    @http.route(
        ['/wepeace_sign/decline/<int:signer_id>/<string:access_token>'],
        type='http', auth='public', methods=['GET', 'POST'], website=True)
    def wepeace_sign_decline(self, signer_id, access_token, reason=None, **kwargs):
        """The signer refuses to sign: the form (GET), then the refusal with its reason (POST, CSRF)."""
        signer_sudo = self._wepeace_signer(signer_id, access_token)
        if not signer_sudo:
            return request.redirect('/my')
        if not self._wepeace_is_open(signer_sudo):
            # the document page answers each of these (refused, signed, expired, closed)
            return request.redirect(f'/sign_oca/document/{signer_id}/{access_token}')
        if not signer_sudo._wepeace_may_decline():
            # not this signer's turn: nothing to refuse yet
            return self._wepeace_render('wepeace_sign.portal_sign_closed', signer_sudo, access_token)
        if request.httprequest.method != 'POST':
            return self._wepeace_render('wepeace_sign.portal_sign_decline', signer_sudo, access_token)
        if not (reason or '').strip():
            return self._wepeace_render(
                'wepeace_sign.portal_sign_decline', signer_sudo, access_token,
                error=request.env._('Enter the reason for refusing to sign.'))
        try:
            # the savepoint undoes the writes made before the error (lock, log, state, note) once it is raised
            with request.env.cr.savepoint():
                signer_sudo._wepeace_decline(access_token, reason)
        except UserError:
            # closed by someone else since the checks above (signed, refused, expired, cancelled), or the refusal
            # failed halfway: the savepoint rolled everything back
            return self._wepeace_render('wepeace_sign.portal_sign_closed', signer_sudo, access_token)
        return self._wepeace_render('wepeace_sign.portal_sign_declined', signer_sudo, access_token)
