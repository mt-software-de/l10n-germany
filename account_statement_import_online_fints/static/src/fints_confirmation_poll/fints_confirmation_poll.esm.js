/* Copyright 2026 Michael Tietz (MT Software) <mtietz@mt-software.de>
 * License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl). */

import {Component, onMounted, onWillUnmount, useRef} from "@odoo/owl";
import {registry} from "@web/core/registry";
import {standardWidgetProps} from "@web/views/widgets/standard_widget_props";

/**
 * Checks for the confirmation of a decoupled TAN request in the banking app:
 * clicks the confirmation button of the dialog for the user, after the
 * seconds given by the server (poll_wait). The server answers with the dialog
 * of the next check, as long as the confirmation is pending, or finishes.
 */
export class FintsConfirmationPoll extends Component {
    static template = "account_statement_import_online_fints.FintsConfirmationPoll";
    static props = {...standardWidgetProps, button: {type: String}};

    setup() {
        this.root = useRef("root");
        onMounted(() => {
            const wait = this.props.record.data.poll_wait;
            if (wait > 0) {
                this.timeout = setTimeout(() => this.poll(), wait * 1000);
            }
        });
        onWillUnmount(() => clearTimeout(this.timeout));
    }

    poll() {
        const dialog = this.root.el && this.root.el.closest(".modal");
        const button =
            dialog &&
            dialog.querySelector(`.modal-footer button[name="${this.props.button}"]`);
        // Not while the user already clicked it
        if (button && !button.disabled) {
            button.click();
        }
    }
}

export const fintsConfirmationPoll = {
    component: FintsConfirmationPoll,
    extractProps: ({attrs}) => ({button: attrs.button}),
};

registry.category("view_widgets").add("fints_confirmation_poll", fintsConfirmationPoll);
