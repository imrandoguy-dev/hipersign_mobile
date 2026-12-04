// Copyright (c) 2026, Hipersign Technologies and contributors
// For license information, please see license.txt

// The written report reads as cards: a summary strip, "Work done today", then one card per site
// with everything done there. The person writing it adds / edits / removes sites from the cards;
// everyone else just reads them. Same record the Hipersign app reads and writes.

const HDR_CSS = `
.hdr-wrap{display:flex;flex-direction:column;gap:14px;margin-top:4px}
.hdr-strip{display:flex;flex-wrap:wrap;gap:10px;align-items:center}
.hdr-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 12px;border-radius:999px;font-size:12.5px;font-weight:600}
.hdr-pill.ok{background:var(--green-highlight-color,#e4f5e9);color:var(--green-600,#2e7d32)}
.hdr-pill.draft{background:var(--orange-highlight-color,#fff1e0);color:var(--orange-600,#b26a00)}
.hdr-stat{display:flex;flex-direction:column;min-width:86px;padding:8px 12px;border-radius:10px;background:var(--subtle-fg,#f4f5f6)}
.hdr-stat b{font-size:17px;line-height:1.2;color:var(--heading-color,#1f272e)}
.hdr-stat span{font-size:11.5px;color:var(--text-muted,#6c7680);text-transform:uppercase;letter-spacing:.04em}
.hdr-card{border:1px solid var(--border-color,#e2e6e9);border-radius:12px;background:var(--card-bg,#fff);overflow:hidden}
.hdr-card-h{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid var(--border-color,#e2e6e9);background:var(--subtle-fg,#f8f9fa)}
.hdr-num{flex:none;width:26px;height:26px;border-radius:50%;display:grid;place-items:center;font-size:12px;font-weight:700;background:var(--primary,#2490ef);color:#fff}
.hdr-title{flex:1;min-width:0;font-weight:600;font-size:14.5px;color:var(--heading-color,#1f272e);overflow-wrap:anywhere}
.hdr-acts{display:flex;gap:4px}
.hdr-acts button{border:0;background:transparent;color:var(--text-muted,#6c7680);padding:4px 8px;border-radius:6px;font-size:12.5px;cursor:pointer}
.hdr-acts button:hover{background:var(--gray-200,#e9ecef);color:var(--text-color,#1f272e)}
.hdr-body{padding:12px 16px 14px;font-size:13.5px;line-height:1.6;color:var(--text-color,#1f272e);overflow-wrap:anywhere}
.hdr-body p{margin:0 0 6px}.hdr-body p:last-child{margin:0}
.hdr-body ul{margin:0 0 6px;padding-left:20px}.hdr-body li{margin:2px 0}
.hdr-sec{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:4px}
.hdr-sec h5{margin:0;font-size:13px;font-weight:600;text-transform:uppercase;letter-spacing:.05em;color:var(--text-muted,#6c7680)}
.hdr-empty{padding:18px;border:1px dashed var(--border-color,#d1d8dd);border-radius:12px;text-align:center;color:var(--text-muted,#6c7680);font-size:13px}
.hdr-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}
@media (max-width:640px){.hdr-grid{grid-template-columns:1fr}}
`;

function hdr_text(txt) {
	// Plain text -> paragraphs and bullet lists ("- ", "* ", "• " or "1. " lines), safely escaped.
	const lines = String(txt || "").replace(/\r/g, "").split("\n");
	let html = "", list = null;
	const close = () => { if (list) { html += `</${list}>`; list = null; } };
	for (const raw of lines) {
		const line = raw.trim();
		if (!line) { close(); continue; }
		const bullet = line.match(/^([-*•])\s+(.*)$/);
		const numbered = line.match(/^\d+[.)]\s+(.*)$/);
		if (bullet || numbered) {
			const tag = bullet ? "ul" : "ol";
			if (list !== tag) { close(); html += `<${tag}>`; list = tag; }
			html += `<li>${frappe.utils.escape_html(bullet ? bullet[2] : numbered[1])}</li>`;
		} else {
			close();
			html += `<p>${frappe.utils.escape_html(line)}</p>`;
		}
	}
	close();
	return html || `<p class="text-muted">${__("Nothing written")}</p>`;
}

function hdr_can_edit(frm) {
	const admin = frappe.user.has_role("System Manager");
	const own = !frm.doc.user || frm.doc.user === frappe.session.user;
	return (own || admin) && frm.perm[0] && frm.perm[0].write;
}

function hdr_site_dialog(frm, row) {
	const d = new frappe.ui.Dialog({
		title: row ? __("Edit site") : __("Add a site"),
		size: "large",
		fields: [
			{ fieldname: "site_name", fieldtype: "Data", label: __("Site / client"), reqd: 1, default: row ? row.site_name : "" },
			{
				fieldname: "work_done", fieldtype: "Text", label: __("Work done at this site"), reqd: 1,
				default: row ? row.work_done : "",
				description: __("One point per line. Start a line with - to make a bullet list."),
			},
		],
		primary_action_label: row ? __("Update") : __("Add site"),
		primary_action(v) {
			const r = row || frm.add_child("sites");
			r.site_name = (v.site_name || "").trim();
			r.work_done = (v.work_done || "").trim();
			frm.refresh_field("sites");
			frm.dirty();
			d.hide();
			hdr_render(frm);
		},
	});
	d.show();
	d.$wrapper.find("textarea").css("min-height", "220px");
}

function hdr_render(frm) {
	const field = frm.fields_dict.report_view;
	if (!field) return;
	const doc = frm.doc;
	const edit = hdr_can_edit(frm);
	const sites = doc.sites || [];
	const submitted = doc.report_status === "Submitted";

	// The person writing sees the Work Done box; readers get it as a card instead.
	frm.toggle_display("work_done", edit);

	const stat = (v, l) => `<div class="hdr-stat"><b>${v || 0}</b><span>${l}</span></div>`;
	const pill = submitted
		? `<span class="hdr-pill ok">✓ ${__("Submitted")}${doc.submitted_on ? " · " + frappe.datetime.str_to_user(doc.submitted_on) : ""}</span>`
		: `<span class="hdr-pill draft">● ${__("Draft – not submitted")}</span>`;

	let html = `<style>${HDR_CSS}</style><div class="hdr-wrap">`;
	html += `<div class="hdr-strip">${pill}</div>`;
	html += `<div class="hdr-strip">${stat(sites.length, __("Sites"))}${stat(doc.calls_made, __("Calls"))}${stat(doc.calls_connected, __("Connected"))}${stat(doc.done_count, __("Done"))}${stat(doc.not_done_count, __("Not done"))}</div>`;

	if (!edit) {
		html += `<div class="hdr-sec"><h5>${__("Work done today")}</h5></div>`;
		html += (doc.work_done || "").trim()
			? `<div class="hdr-card"><div class="hdr-body">${hdr_text(doc.work_done)}</div></div>`
			: `<div class="hdr-empty">${__("No general notes – see the sites below.")}</div>`;
	}

	html += `<div class="hdr-sec"><h5>${__("Sites worked at")} (${sites.length})</h5>${
		edit ? `<button class="btn btn-sm btn-default hdr-add">+ ${__("Add site")}</button>` : ""
	}</div>`;
	if (!sites.length) {
		html += `<div class="hdr-empty">${edit ? __("No sites. Went to a site? Click “Add site”.") : __("No site work on this day.")}</div>`;
	} else {
		html += `<div class="hdr-grid">`;
		sites.forEach((s, i) => {
			html += `<div class="hdr-card">
				<div class="hdr-card-h">
					<span class="hdr-num">${i + 1}</span>
					<span class="hdr-title">${frappe.utils.escape_html(s.site_name || "")}</span>
					${edit ? `<span class="hdr-acts"><button data-act="edit" data-name="${s.name}">${__("Edit")}</button><button data-act="del" data-name="${s.name}">${__("Remove")}</button></span>` : ""}
				</div>
				<div class="hdr-body">${hdr_text(s.work_done)}</div>
			</div>`;
		});
		html += `</div>`;
	}
	html += `</div>`;

	const $w = $(field.wrapper).html(html);
	$w.find(".hdr-add").on("click", () => hdr_site_dialog(frm));
	$w.find("[data-act=edit]").on("click", (e) => {
		const row = sites.find((r) => r.name === e.currentTarget.dataset.name);
		if (row) hdr_site_dialog(frm, row);
	});
	$w.find("[data-act=del]").on("click", (e) => {
		const row = sites.find((r) => r.name === e.currentTarget.dataset.name);
		if (!row) return;
		frappe.confirm(__("Remove {0} from this report?", [frappe.utils.escape_html(row.site_name || __("this site"))]), () => {
			frappe.model.clear_doc(row.doctype, row.name);
			frm.doc.sites = (frm.doc.sites || []).filter((r) => r.name !== row.name);
			frm.doc.sites.forEach((r, i) => (r.idx = i + 1));
			frm.refresh_field("sites");
			frm.dirty();
			hdr_render(frm);
		});
	});
}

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
			frm.set_intro(__("Submitted. You can still correct it and save."), "green");
		} else if (!frm.is_new()) {
			frm.set_intro(__("Draft – not sent yet. Press Submit Report when your day is done."), "orange");
		}
		hdr_render(frm);
	},
	after_save(frm) {
		hdr_render(frm);
	},
});
