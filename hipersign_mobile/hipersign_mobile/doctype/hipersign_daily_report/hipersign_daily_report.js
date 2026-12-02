// Copyright (c) 2026, Hipersign Technologies and contributors
// For license information, please see license.txt

frappe.ui.form.on("Hipersign Daily Report", {
	refresh(frm) {
		const admin = frappe.user.has_role("System Manager");
		const own = !frm.doc.user || frm.doc.user === frappe.session.user;
		frm.set_df_property("user", "read_only", admin ? 0 : 1);
		frm.set_df_property("report_status", "read_only", 1);
		if (frm.is_new() && !frm.doc.user) frm.set_value("user", frappe.session.user);

		if ((own || admin) && frm.doc.report_status !== "Submitted") {
			frm.page.set_primary_action(__("Submit Report"), () => {
				const has_work = (frm.doc.work_done || "").trim() || (frm.doc.sites || []).length;
				if (!has_work) {
					frappe.msgprint(__("Write the work you did today, or add a site with the work done there, before submitting."));
					return;
				}
				frm.set_value("report_status", "Submitted");
				frm.save();
			});
			frm.page.set_secondary_action(__("Save Draft"), () => frm.save());
		}
		if (frm.doc.report_status === "Submitted") {
			frm.set_intro(
				__("Submitted {0}. You can still correct it and save.", [
					frm.doc.submitted_on ? frappe.datetime.str_to_user(frm.doc.submitted_on) : "",
				]),
				"green"
			);
		} else if (!frm.is_new()) {
			frm.set_intro(__("Draft - not sent yet. Press Submit Report when your day is done."), "orange");
		}
	},
});
