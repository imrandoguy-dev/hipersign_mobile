from __future__ import annotations

import datetime as dt
import json
import uuid

import frappe

try:
	from frappe.tests import IntegrationTestCase as TestCase
except ImportError:  # Frappe v15
	from frappe.tests.utils import FrappeTestCase as TestCase

from hipersign_mobile.api import calls
from hipersign_mobile.hipersign_mobile.report.calling_activity import calling_activity as report
from hipersign_mobile.tests.utils import call, make_customer, make_user

NUM = "+91 98950 55001"
E164 = "+919895055001"


def _at(minutes_ago: int) -> str:
	return (dt.datetime.now(dt.UTC) - dt.timedelta(minutes=minutes_ago)).isoformat()


def _call(key, minutes_ago, duration, number=NUM, direction="outgoing", via_app=False, work_sim=False):
	return {"key": key, "number": number, "started_at": _at(minutes_ago), "duration": duration,
			"direction": direction, "via_app": via_app, "work_sim": work_sim}


class TestCalls(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.caller = make_user("sales1")
		cls.other = make_user("sales2")
		cls.manager = make_user("manager")
		make_customer("HM Call Customer", NUM)

	def setUp(self):
		frappe.db.delete("Mobile Call Log", {"phone": ["in", [E164, "+919895055999"]]})
		frappe.db.commit()
		self.p = uuid.uuid4().hex[:6]

	def _sync(self, user, items):
		r = call(calls.sync, user, calls=json.dumps(items))
		frappe.db.commit()
		return r

	def test_new_until_connected_then_follow_up(self):
		r = self._sync(self.caller, [
			_call(f"{self.p}1", 50, 0),    # not answered -> New (attempt)
			_call(f"{self.p}2", 40, 95),   # first connected -> New
			_call(f"{self.p}3", 30, 0),    # after a connected call -> Follow-up (not connected)
			_call(f"{self.p}4", 20, 60),   # Follow-up, connected
		])
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["saved"], 4)
		logs = frappe.get_all("Mobile Call Log", filters={"phone": E164}, fields=["call_type", "connected", "party", "source"],
							  order_by="call_datetime asc")
		self.assertEqual([(l.call_type, l.connected) for l in logs], [("New", 0), ("New", 1), ("Follow-up", 0), ("Follow-up", 1)])
		self.assertEqual(logs[0].party, "HM Call Customer")
		self.assertEqual(logs[0].source, "Phone App")
		# Re-sending the same calls stores nothing twice.
		again = self._sync(self.caller, [_call(f"{self.p}1", 50, 0)])
		self.assertEqual(again["data"]["saved"], 0)

	def test_follow_up_counts_company_wide_and_late_sync_promotes(self):
		self._sync(self.other, [_call(f"{self.p}a", 30, 0)])  # other caller, unanswered: New
		self._sync(self.caller, [_call(f"{self.p}b", 60, 40)])  # earlier connected call synced later
		later = frappe.get_value("Mobile Call Log", {"sync_key": f"{self.other}:{self.p}a"}, "call_type")
		self.assertEqual(later, "Follow-up")

	def test_personal_calls_are_never_stored(self):
		r = self._sync(self.caller, [_call(f"{self.p}x", 10, 30, number="+91 98950 55999")])
		self.assertEqual(r["data"], {"saved": 0, "skipped": 1})
		# ...unless it was made from Hipersign (e.g. dial pad to a new number).
		r = self._sync(self.caller, [_call(f"{self.p}y", 10, 30, number="+91 98950 55999", via_app=True)])
		self.assertEqual(r["data"]["saved"], 1)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"sync_key": f"{self.caller}:{self.p}y"}, "source"), "Hipersign")
		# ...or it was on the work SIM chosen in the app (every call there is work).
		r = self._sync(self.caller, [_call(f"{self.p}z", 10, 30, number="+91 98950 55998", work_sim=True)])
		self.assertEqual(r["data"]["saved"], 1)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"sync_key": f"{self.caller}:{self.p}z"}, "source"), "Phone App")

	def test_visibility(self):
		self._sync(self.caller, [_call(f"{self.p}v", 5, 20)])
		name = frappe.db.get_value("Mobile Call Log", {"sync_key": f"{self.caller}:{self.p}v"})
		frappe.set_user(self.other)
		try:
			self.assertNotIn(name, frappe.get_list("Mobile Call Log", pluck="name"))
		finally:
			frappe.set_user("Administrator")
		frappe.set_user(self.manager)
		try:
			self.assertIn(name, frappe.get_list("Mobile Call Log", pluck="name", limit=1000))
		finally:
			frappe.set_user("Administrator")

	def test_report_and_today_summary(self):
		self._sync(self.caller, [
			_call(f"{self.p}r1", 30, 0),
			_call(f"{self.p}r2", 20, 120),
			_call(f"{self.p}r3", 10, 60),
			_call(f"{self.p}r4", 5, 45, direction="incoming"),
		])
		today = frappe.utils.today()
		cols, rows, _msg, chart, summary = report.execute(
			{"from_date": today, "to_date": today, "caller": self.caller, "group_by": "Day and Caller"}
		)
		row = rows[0]
		self.assertGreaterEqual(row["total"], 3)
		self.assertEqual(row["total"], row["new_calls"] + row["followups"])
		self.assertGreaterEqual(row["connected"], 2)
		self.assertGreaterEqual(row["talk_time"], 180)
		self.assertGreaterEqual(row["incoming"], 1)
		self.assertEqual(row["caller_name"], frappe.utils.get_fullname(self.caller))
		self.assertIn("Calls Made", [s["label"] for s in summary])
		self.assertEqual(len(chart["data"]["labels"]), 1)
		for g in ("Caller", "Day"):
			self.assertTrue(report.execute({"from_date": today, "to_date": today, "group_by": g})[1])
		s = call(calls.today_summary, self.caller)
		self.assertGreaterEqual(s["data"]["total"], 3)

	def test_calls_list(self):
		self._sync(self.caller, [_call(f"{self.p}l1", 30, 0), _call(f"{self.p}l2", 20, 75)])
		self._sync(self.other, [_call(f"{self.p}l3", 10, 40)])
		r = call(calls.list_calls, self.caller)
		self.assertTrue(r["success"], r)
		mine = [i for i in r["data"]["items"] if i["phone"] == E164]
		self.assertEqual([(i["connected"], i["duration"]) for i in mine], [(True, 75), (False, 0)])  # newest first
		self.assertEqual(mine[0]["party"]["name"], "HM Call Customer")
		self.assertEqual(mine[0]["party"]["kind"], "Customer")
		self.assertIn("today", r["data"])

		missed = call(calls.list_calls, self.caller, filter="not_connected")["data"]["items"]
		self.assertEqual([i["duration"] for i in missed if i["phone"] == E164], [0])
		self.assertEqual(len(call(calls.list_calls, self.caller, query="HM Call")["data"]["items"]) >= 2, True)

		# a salesperson can't see the team; a manager can
		self.assertFalse(call(calls.list_calls, self.caller, scope="team")["success"])
		team = call(calls.list_calls, self.manager, scope="team")["data"]["items"]
		self.assertEqual({i["caller"] for i in team if i["phone"] == E164}, {self.caller, self.other})

		# a manager can look at one caller's calls; the caller can't list the team's callers
		one = call(calls.list_calls, self.manager, scope="team", person=self.other)["data"]
		self.assertEqual({i["caller"] for i in one["items"]}, {self.other})
		self.assertIn("today", one)
		self.assertFalse(call(calls.team_callers, self.caller)["success"])
		people = call(calls.team_callers, self.manager)["data"]["items"]
		self.assertIn(self.other, [p["id"] for p in people])

	def test_not_reached_list(self):
		self._sync(self.caller, [_call(f"{self.p}n1", 30, 0), _call(f"{self.p}n2", 20, 0)])
		r = call(calls.list_calls, self.caller, filter="not_reached")
		self.assertTrue(r["success"], r)
		row = [i for i in r["data"]["items"] if i["phone"] == E164]
		self.assertEqual(len(row), 1)  # one row per number
		self.assertEqual(row[0]["attempts"], 2)
		# once anyone reaches the number it leaves the list
		self._sync(self.other, [_call(f"{self.p}n3", 10, 50)])
		r = call(calls.list_calls, self.caller, filter="not_reached")
		self.assertEqual([i for i in r["data"]["items"] if i["phone"] == E164], [])

	def test_new_reached_list(self):
		self._sync(self.caller, [_call(f"{self.p}r1", 25, 40)])  # a first call that connected
		r = call(calls.list_calls, self.caller, filter="new_reached")
		self.assertTrue(r["success"], r)
		rows = [i for i in r["data"]["items"] if i["phone"] == E164]
		self.assertEqual(len(rows), 1)
		self.assertTrue(rows[0]["connected"])
		self.assertGreaterEqual(r["data"]["today"]["new_reached"], 1)
		# A later call to the same number is a follow-up, not a new one.
		self._sync(self.caller, [_call(f"{self.p}r2", 5, 30)])
		r = call(calls.list_calls, self.caller, filter="new_reached")
		self.assertEqual(len([i for i in r["data"]["items"] if i["phone"] == E164]), 1)

	def test_call_shows_the_lead_created_later(self):
		num = "+91 98950 5" + self.p[:4].translate(str.maketrans("abcdef", "123456"))
		self._sync(self.caller, [_call(f"{self.p}z", 15, 30, number=num, via_app=True)])
		row = [i for i in call(calls.list_calls, self.caller)["data"]["items"] if i["phone"].endswith(num[-5:])]
		self.assertIsNone(row[0]["party"])
		# lead typed later in Desk without +91
		digits = "".join(ch for ch in num if ch.isdigit())[2:]
		lead = frappe.get_doc({"doctype": "CRM Lead", "first_name": f"Later {self.p}", "mobile_no": digits, "status": "New"}).insert(ignore_permissions=True)
		frappe.db.set_value("Mobile Call Log", {"phone": "+91" + digits}, {"party": None, "party_doctype": None, "party_name": None})
		frappe.db.commit()
		row = [i for i in call(calls.list_calls, self.caller)["data"]["items"] if i["phone"].endswith(num[-5:])]
		self.assertEqual(row[0]["party"]["id"], lead.name)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"phone": "+91" + digits}, "party"), lead.name)
