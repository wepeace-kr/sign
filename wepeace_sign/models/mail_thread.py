from odoo import models

# context key: the model whose description names the record in the header of a notification sent without a record
# (the signers' invitation of sign_oca is notified from mail.thread, whose layout would print "Your document")
MODEL_DESCRIPTION_KEY = 'wepeace_sign_model_description'


class MailThread(models.AbstractModel):
    _inherit = 'mail.thread'

    def message_notify(self, **kwargs):
        model = self.env.context.get(MODEL_DESCRIPTION_KEY)
        if model and not kwargs.get('model_description'):
            # in the language of the notification (the signer's, set by the caller)
            kwargs['model_description'] = self.with_context(lang=self.env.lang)._get_model_description(model)
            # used here only: not handed to what the notification calls
            return super(MailThread, self.with_context(**{MODEL_DESCRIPTION_KEY: False})).message_notify(**kwargs)
        return super().message_notify(**kwargs)
