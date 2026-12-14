from . import controllers, models


def _wepeace_sign_post_init(env):
    # B8: the signers get the signed document by mail once everybody has signed (sign_oca company setting)
    env['res.company'].search([]).write({'sign_oca_send_sign_request_copy': True})
