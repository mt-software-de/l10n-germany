# Copyright 2026 Michael Tietz (MT Software) <mtietz@mt-software.de>
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models
from odoo.exceptions import UserError


class OnlineBankStatementFintsPin(models.TransientModel):
    _name = "online.bank.statement.fints.pin"
    _inherit = "online.bank.statement.fints.tan.mixin"
    _description = "Enter the PIN of a FinTS provider to connect it"

    provider_id = fields.Many2one(
        comodel_name="online.bank.statement.provider",
        required=True,
        ondelete="cascade",
    )

    def action_connect(self):
        self.ensure_one()
        if not self.env.context.get("fints_pin"):
            raise UserError(self.env._("Enter the PIN."))
        return self.provider_id.action_fints_connect()
