# Copyright (c) 2026, Hipersign Technologies and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate, now_datetime, today


class HipersignDailyReport(Document):
	"""One person's day. Two parts:
	- written by the employee (in the app or here in ERP): Work Done Today + Sites Worked At,
	  saved as Draft and then Submitted;
	- automatic (calls, due work done / not done), filled when the report is submitted and
	  again by the evening job when the daily report is switched on."""

	def validate(self):
		self._own_report_only()
		if getdate(self.report_date) > getdate(today()):
			frappe.throw(_("You can't write a report for a future day."))
		self.user_name = frappe.utils.get_fullname(self.user)
		dup = frappe.db.get_value(
			self.doctype, {"user": self.user, "report_date": self.report_date, "name": ["!=", self.name or ""]}, "name"
		)
		if dup:
			frappe.throw(
				_("{0} already has a report for {1}: {2}. Open that one to change it.").format(
					self.user_name, frappe.format(self.report_date, "Date"), dup
				)
			)
		for s in self.sites:
			s.site_name = (s.site_name or "").strip()
			if s.from_time and s.to_time and str(s.to_time) < str(s.from_time):
				frappe.throw(_("Row {0}: \"To\" time is before \"From\" time at {1}.").format(s.idx, s.site_name))
		self.report_status = self.report_status or "Draft"
		if self.report_status == "Submitted":
			if not (self.work_done or "").strip() and not self.sites:
				frappe.throw(_("Write the work you did today, or add a site with the work done there, before submitting."))
			if not self.submitted_on:
				self.submitted_on = now_datetime()
			if not self.flags.auto_filled:
				self._fill_automatic()
		else:
			self.submitted_on = None

	def _own_report_only(self):
		if self.flags.ignore_permissions:
			return  # the app API / evening job, which check this themselves
		me = frappe.session.user
		if me == "Administrator" or "System Manager" in frappe.get_roles(me):
			return
		if self.is_new() and not self.user:
			self.user = me
		if self.user != me:
			frappe.throw(_("You can only write your own daily report."), frappe.PermissionError)

	def _fill_automatic(self):
		"""Calls and due work of that day, so the submitted report is complete."""
		try:
			from hipersign_mobile.services import daily_report as dr

			dr.apply_auto(self, dr.build(self.user, getdate(self.report_date)))
		except Exception:
			frappe.log_error(title=f"Hipersign daily report: automatic part for {self.user}")
