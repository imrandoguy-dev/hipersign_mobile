"""Contact persons, trial notes, and new numbers from Google Maps."""

from __future__ import annotations

import datetime as dt
import json
import uuid
from unittest.mock import patch

import frappe

try:
	from frappe.tests import IntegrationTestCase as TestCase
except ImportError:  # Frappe v15
	from frappe.tests.utils import FrappeTestCase as TestCase

from hipersign_mobile.api import activities, calls, customers, prospects, reports, trials
from hipersign_mobile.services import prospects as psvc
from hipersign_mobile.tests.utils import call, future, make_customer, make_lead, make_slot, make_user


def _n():
	return str(uuid.uuid4().int)[:5]


def _place(name, phone):
	return {"id": f"gp-{name}", "displayName": {"text": name}, "formattedAddress": f"{name} road, Kochi",
			"googleMapsUri": f"https://maps.google.com/?cid={name}", "internationalPhoneNumber": phone}


class TestContactsAndProspects(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.sales = make_user("sales1")
		cls.sales2 = make_user("sales2")
		cls.manager = make_user("manager")
		cls.caller = make_user("caller")
		cls.adder = make_user("adder")  # cold caller + Hipersign Add Number
		cls.trainer = make_user("trainer")
		if not frappe.db.exists("CRM Lead Source", "Google Maps"):
			frappe.get_doc({"doctype": "CRM Lead Source", "source_name": "Google Maps"}).insert(ignore_permissions=True)
		s = frappe.get_single("Hipersign Mobile Settings")
		s.update({"google_maps_api_key": "test-key", "google_lead_source": "Google Maps"})
		s.save(ignore_permissions=True)
		frappe.db.commit()

	def setUp(self):
		frappe.cache.delete_keys("hipersign_mobile:rl:")  # many calls in one run: no rate limit

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()

	# ------------------------------------------------------------ contact persons

	def test_add_contact_person_and_use_it_on_a_follow_up(self):
		lead = make_lead(f"HM Contacts {_n()}", f"+91 97461 {_n()}", owner=self.sales)
		r = call(customers.add_contact, self.sales, doctype="CRM Lead", name=lead, full_name="Anu Accounts",
				 phone=f"+91 97462 {_n()}", designation="Accountant")
		self.assertTrue(r["success"], r)
		cid = r["data"]["id"]
		people = call(customers.contacts, self.sales, doctype="CRM Lead", name=lead)["data"]["items"]
		self.assertEqual([p["id"] for p in people], [None, cid])  # main contact first
		# The new number is callable from the lead too.
		d = call(customers.get_detail, self.sales, doctype="CRM Lead", name=lead)["data"]
		self.assertIn(r["data"]["phone"]["e164"], [p["e164"] for p in d["phones"]])
		start = future(2, 11)
		a = call(activities.create_activity, self.sales, title="Call Anu", activity_type="Follow-up",
				 reference_doctype="CRM Lead", reference_name=lead, start=start.isoformat(),
				 end=(start + dt.timedelta(minutes=15)).isoformat(), contact=cid, idempotency_key=f"c{_n()}{_n()}")
		self.assertTrue(a["success"], a)
		self.assertEqual(a["data"]["activity"]["contact"]["name"], "Anu Accounts")
		# Clearing it goes back to the main contact.
		u = call(activities.update_activity, self.sales, activity_id=a["data"]["activity"]["id"], contact="")
		self.assertTrue(u["success"], u)
		self.assertIsNone(u["data"]["activity"].get("contact"))

	def test_contact_of_another_customer_is_refused(self):
		lead = make_lead(f"HM C1 {_n()}", f"+91 97463 {_n()}", owner=self.sales)
		other = make_lead(f"HM C2 {_n()}", f"+91 97464 {_n()}", owner=self.sales)
		cid = call(customers.add_contact, self.sales, doctype="CRM Lead", name=other, full_name="Not Here",
				   phone=f"+91 97465 {_n()}")["data"]["id"]
		start = future(2, 12)
		a = call(activities.create_activity, self.sales, title="x", activity_type="Follow-up",
				 reference_doctype="CRM Lead", reference_name=lead, start=start.isoformat(),
				 end=(start + dt.timedelta(minutes=15)).isoformat(), contact=cid, idempotency_key=f"c{_n()}{_n()}")
		self.assertFalse(a["success"])

	# ------------------------------------------------------------ trial notes

	def test_trial_note_saved_on_trial_and_customer(self):
		cust = make_customer(f"HM Trial Notes {_n()}", f"+91 97466 {_n()}")
		slot = make_slot(self.trainer, future(5, hour=10))
		b = call(trials.book_trial, self.sales, trainer_slot=slot, customer=cust, booking_type="ERP Trial",
				 idempotency_key=f"t{_n()}{_n()}")
		self.assertTrue(b["success"], b)
		bid = b["data"]["booking"]["id"]
		r = call(trials.add_note, self.sales, booking_id=bid, text="Wants payroll too")
		self.assertTrue(r["success"], r)
		self.assertIn("Wants payroll too", r["data"]["booking"]["notes"])
		r = call(trials.add_note, self.trainer, booking_id=bid, text="Day 1 done")
		self.assertTrue(r["success"], r)
		self.assertEqual(len(r["data"]["booking"]["notes"].splitlines()), 2)
		self.assertEqual(frappe.db.count("FCRM Note", {"reference_doctype": "Customer", "reference_docname": cust}), 2)

	# ------------------------------------------------------------ new numbers

	def _find(self, places, **kw):
		with patch.object(psvc, "_search", side_effect=[(places, None)] * 5):
			return call(prospects.find, self.manager, business="solar companies", places="Kochi",
						count=kw.get("count", 10), callers=json.dumps(kw.get("callers", [self.caller, self.sales2])))

	def test_find_skips_known_numbers_and_shares_out(self):
		known = f"+91 97467 {_n()}"
		make_customer(f"HM Known {_n()}", known)
		a, b, c = (f"+91 97468 {_n()}" for _ in range(3))
		r = self._find([_place("Sun A", a), _place("Known", known), _place("Sun B", b), _place("No phone", None), _place("Sun C", c)])
		self.assertTrue(r["success"], r)
		self.assertEqual((r["data"]["found"], r["data"]["skipped_known"], r["data"]["no_phone"]), (3, 1, 1))
		self.assertEqual(sorted(x["count"] for x in r["data"]["per_caller"]), [1, 2])
		mine = call(prospects.get_list, self.caller)["data"]
		self.assertEqual(len(mine["items"]), 2)
		self.assertEqual(mine["counts"]["to_call"], 2)
		# Searching again doesn't give the same numbers twice.
		again = self._find([_place("Sun A", a)])
		self.assertEqual(again["data"]["found"], 0)
		# A salesperson can't run searches.
		self.assertFalse(call(prospects.find, self.sales, business="x", places="y", count=1, callers=self.sales)["success"])

	def test_add_number_role_finds_numbers_for_own_list_only(self):
		# A plain cold caller can't search; the "Hipersign Add Number" permission unlocks it.
		self.assertFalse(call(prospects.callers, self.caller)["success"])
		x, y = (f"+91 97469 {_n()}" for _ in range(2))
		# The caller list for a non-manager is just themself.
		people = call(prospects.callers, self.adder)["data"]["items"]
		self.assertEqual([p["id"] for p in people], [self.adder])
		# Even when they pick someone else, the numbers go on their own list.
		with patch.object(psvc, "_search", side_effect=[([_place("Own A", x), _place("Own B", y)], None)] * 5):
			r = call(prospects.find, self.adder, business="solar companies", places="Kochi", count=5,
					 callers=json.dumps([self.sales2]))
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["found"], 2)
		self.assertEqual(call(prospects.get_list, self.adder)["data"]["counts"]["to_call"], 2)
		# They still can't see other people's numbers.
		self.assertFalse(call(prospects.get_list, self.adder, person="all")["success"])

	def test_add_number_from_google_link(self):
		from hipersign_mobile.services import google_places

		num = f"+91 97470 {_n()}"
		place = {"place_id": f"gp-link-{_n()}", "name": "Link Solar", "address": "MG Road, Kochi, Kerala 682016",
				 "maps_url": "https://maps.google.com/?cid=1", "phone": num}
		link = "https://maps.app.goo.gl/abc123"
		with patch.object(google_places, "enabled", return_value=True), \
			patch.object(google_places, "query_from_shared", return_value="Link Solar"), \
			patch.object(google_places, "place_with_phone", return_value=place):
			# Not allowed without the permission.
			self.assertFalse(call(prospects.add_number, self.caller, link=link)["success"])
			# Preview fetches name / phone / address, saves nothing.
			r = call(prospects.add_number, self.adder, link=link, preview=1)
			self.assertTrue(r["success"], r)
			self.assertEqual((r["data"]["number"]["business_name"], r["data"]["saved"]), ("Link Solar", False))
			self.assertEqual(r["data"]["number"]["address"], "MG Road, Kochi, Kerala 682016")
			self.assertFalse(frappe.db.exists(psvc.DOCTYPE, {"business_name": "Link Solar"}))
			# A non-manager can't give it to someone else: it goes on their own list.
			r = call(prospects.add_number, self.adder, link=link, assign_to=self.sales2)
			self.assertTrue(r["success"], r)
			self.assertEqual(r["data"]["prospect"]["assigned_to"], self.adder)
			self.assertEqual(r["data"]["prospect"]["maps_url"], "https://maps.google.com/?cid=1")
			# The same number twice is refused.
			again = call(prospects.add_number, self.adder, link=link)
			self.assertFalse(again["success"])

		# A manager can add a typed number and give it to another user.
		typed = f"+91 97471 {_n()}"
		r = call(prospects.add_number, self.manager, phone=typed, name="Typed Traders", assign_to=self.caller)
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["prospect"]["assigned_to"], self.caller)
		mine = call(prospects.get_list, self.caller)["data"]["items"]
		self.assertIn("Typed Traders", [p["name"] for p in mine])

	def test_filter_by_place_and_industry_and_page(self):
		nums = [f"+91 97473 {_n()}" for _ in range(3)]
		self._find([_place(f"Pg {i}", n) for i, n in enumerate(nums)], callers=[self.caller])
		f = call(prospects.filters, self.caller)["data"]
		self.assertIn({"value": "Kochi", "count": f["places"][0]["count"]}, f["places"])
		self.assertIn("solar companies", [x["value"] for x in f["industries"]])
		page = call(prospects.get_list, self.caller, place="Kochi", industry="solar companies", page_size=2)["data"]
		self.assertEqual(len(page["items"]), 2)
		self.assertEqual(page["next_cursor"], "2")
		rest = call(prospects.get_list, self.caller, place="Kochi", industry="solar companies", page_size=2, cursor="2")["data"]
		self.assertGreaterEqual(len(rest["items"]), 1)
		self.assertEqual(call(prospects.get_list, self.caller, place="Nowhere")["data"]["counts"]["to_call"], 0)

	def test_call_over_5_seconds_makes_a_lead_shorter_stays(self):
		long_n, short_n = f"+91 97469 {_n()}", f"+91 97460 {_n()}"
		self._find([_place("Long Talk", long_n), _place("Short Ring", short_n)], callers=[self.caller])
		when = (frappe.utils.now_datetime() - dt.timedelta(minutes=5)).isoformat()
		r = call(calls.sync, self.caller, calls=json.dumps([
			{"key": f"k{_n()}", "number": long_n, "started_at": when, "duration": 40, "direction": "outgoing", "via_app": True},
			{"key": f"k{_n()}", "number": short_n, "started_at": when, "duration": 3, "direction": "outgoing", "via_app": False},
		]))
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["saved"], 2)  # the new number counts as work even from the phone dialer
		items = {p["name"]: p for p in call(prospects.get_list, self.caller, tab="converted")["data"]["items"]}
		self.assertIn("Long Talk", items)
		lead = items["Long Talk"]["lead"]
		self.assertEqual(frappe.db.get_value("CRM Lead", lead, "lead_owner"), self.caller)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"phone": psvc.normalize_phone(long_n)}, "party"), lead)
		todo = {p["name"]: p for p in call(prospects.get_list, self.caller)["data"]["items"]}
		self.assertEqual(todo["Short Ring"]["status"], "Not Connected")
		self.assertEqual(todo["Short Ring"]["attempts"], 1)

	def test_convert_by_hand_and_not_interested(self):
		x, y = f"+91 97470 {_n()}", f"+91 97471 {_n()}"
		self._find([_place("Hand Convert", x), _place("No Thanks", y)], callers=[self.caller])
		todo = {p["name"]: p for p in call(prospects.get_list, self.caller)["data"]["items"]}
		r = call(prospects.convert, self.caller, prospect_id=todo["Hand Convert"]["id"])
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["party"]["doctype"], "CRM Lead")
		r = call(prospects.set_status, self.caller, prospect_id=todo["No Thanks"]["id"], status="Not Interested", notes="Has ERP")
		self.assertTrue(r["success"], r)
		self.assertEqual(call(prospects.get_list, self.caller)["data"]["counts"]["to_call"], 0)
		# Someone else's number can't be touched.
		self.assertFalse(call(prospects.convert, self.sales2, prospect_id=todo["No Thanks"]["id"])["success"])

	# ------------------------------------------------------------ lead -> deal

	def test_report_counts_deals_made_and_follow_ups_that_got_meetings(self):
		from hipersign_mobile.services import timeutil

		lead = make_lead(f"HM Report {_n()}", f"+91 97474 {_n()}", owner=self.sales)
		now = frappe.utils.now_datetime().replace(second=0, microsecond=0)
		r = call(activities.create_activity, self.sales, title="Ring back", activity_type="Follow-up",
				 reference_doctype="CRM Lead", reference_name=lead, start=now.isoformat(),
				 end=(now + dt.timedelta(minutes=5)).isoformat(), idempotency_key=f"r{_n()}{_n()}")
		self.assertTrue(r["success"], r)
		start = future(3, 11)
		m = call(activities.create_activity, self.sales, title="Demo", activity_type="Meeting",
				 reference_doctype="CRM Lead", reference_name=lead, start=start.isoformat(),
				 end=(start + dt.timedelta(hours=1)).isoformat(), idempotency_key=f"m{_n()}{_n()}")
		self.assertTrue(m["success"], m)
		deal = call(customers.convert_to_deal, self.sales, name=lead)["data"]["deal"]
		self.assertEqual(frappe.db.get_value("CRM Deal", deal, "hm_created_by"), self.sales)
		today = str(dt.datetime.now(timeutil.user_tz(self.sales)).date())
		rep = call(reports.get_report, self.sales, date=today)["data"]
		self.assertIn(deal, [d["id"] for d in rep["deals"]])
		self.assertGreaterEqual(rep["deals_new"], 1)
		got = [x for x in rep["followup_meetings"] if x["party"] == deal]
		self.assertEqual(len(got), 1, rep["followup_meetings"])
		self.assertEqual(got[0]["followup"], str(r["data"]["activity"]["id"]))
		# Someone else made nothing.
		other = call(reports.get_report, self.sales2, date=today)["data"]
		self.assertNotIn(deal, [d["id"] for d in other["deals"]])

	def test_convert_lead_to_deal(self):
		lead = make_lead(f"HM Convert {_n()}", f"+91 97472 {_n()}", owner=self.sales)
		start = future(2, 15)
		a = call(activities.create_activity, self.sales, title="Demo", activity_type="Follow-up",
				 reference_doctype="CRM Lead", reference_name=lead, start=start.isoformat(),
				 end=(start + dt.timedelta(minutes=15)).isoformat(), idempotency_key=f"c{_n()}{_n()}")
		self.assertTrue(a["success"], a)
		r = call(customers.convert_to_deal, self.sales, name=lead)
		self.assertTrue(r["success"], r)
		deal = r["data"]["deal"]
		self.assertEqual(frappe.db.get_value("CRM Deal", deal, "lead"), lead)
		self.assertTrue(frappe.db.get_value("CRM Lead", lead, "converted"))
		self.assertEqual(r["data"]["party"]["doctype"], "CRM Deal")
		# The follow-up is on the deal now, and shows on its page.
		task = a["data"]["activity"]["id"]
		self.assertEqual(frappe.db.get_value("CRM Task", task, ["reference_doctype", "reference_docname"]), ("CRM Deal", deal))
		d = call(customers.get_detail, self.sales, doctype="CRM Deal", name=deal)
		self.assertTrue(d["success"], d)
		self.assertIn(str(task), [str(x["id"]) for x in d["data"]["activities"]])
		# Converting again gives the same deal; someone without access can't convert.
		self.assertEqual(call(customers.convert_to_deal, self.sales, name=lead)["data"]["deal"], deal)
		other = make_lead(f"HM Convert2 {_n()}", f"+91 97473 {_n()}", owner=self.sales)
		self.assertFalse(call(customers.convert_to_deal, self.trainer, name=other)["success"])

	# ------------------------------------------------------------ + button: new lead / deal / customer

	def test_create_lead_deal_customer(self):
		r = call(customers.create_party, self.sales, kind="lead", company=f"HM Plus Co {_n()}", person="Ravi K",
				 phone=f"+91 97474 {_n()}", email="ravi@example.com")
		self.assertTrue(r["success"], r)
		self.assertTrue(r["data"]["created"])
		lead = r["data"]["party"]
		self.assertEqual(lead["doctype"], "CRM Lead")
		self.assertEqual(frappe.db.get_value("CRM Lead", lead["id"], "lead_owner"), self.sales)
		# Same number again: the existing lead comes back, nothing new.
		again = call(customers.create_party, self.sales, kind="customer", company="Dup", phone=lead["phones"][0]["e164"])
		self.assertFalse(again["data"]["created"])
		self.assertEqual(again["data"]["party"]["id"], lead["id"])

		d = call(customers.create_party, self.sales, kind="deal", company=f"HM Plus Deal {_n()}", person="Meera",
				 phone=f"+91 97475 {_n()}")
		self.assertTrue(d["success"], d)
		self.assertEqual(d["data"]["party"]["doctype"], "CRM Deal")
		self.assertTrue(call(customers.get_detail, self.sales, doctype="CRM Deal", name=d["data"]["party"]["id"])["success"])

		c = call(customers.create_party, self.sales, kind="customer", company=f"HM Plus Cust {_n()}", person="Anil",
				 phone=f"+91 97476 {_n()}")
		self.assertTrue(c["success"], c)
		cust = c["data"]["party"]
		self.assertEqual(cust["doctype"], "Customer")
		self.assertTrue(cust["phones"])
		# The person who added it can open it.
		self.assertTrue(call(customers.get_detail, self.sales, doctype="Customer", name=cust["id"])["success"])
		people = call(customers.contacts, self.sales, doctype="Customer", name=cust["id"])["data"]["items"]
		self.assertEqual([p["name"] for p in people], ["Anil"])

		self.assertFalse(call(customers.create_party, self.sales, kind="lead")["success"])  # no name

	# ------------------------------------------------------------ Google Business link while editing

	def test_google_business_link_fills_and_saves(self):
		from hipersign_mobile.services import google_places

		self.assertEqual(
			customers._split_address("Shop 4, MG Road, Kochi, Kerala 682016, India"),
			{"address_line1": "Shop 4, MG Road", "city": "Kochi", "state": "Kerala", "pincode": "682016"},
		)
		place = {"name": "Sunrise Solar", "phone": "+91 484 123 4567", "address": "12 Beach Rd, Kochi, Kerala 682001, India",
				 "maps_url": "https://maps.google.com/?cid=42", "place_id": "gp-42"}
		with patch.object(google_places, "enabled", return_value=True), \
			patch.object(google_places, "query_from_shared", return_value="Sunrise Solar Kochi"), \
			patch.object(google_places, "place_with_phone", return_value=place):
			r = call(customers.google_link, self.sales, url="https://maps.app.goo.gl/abc")
		self.assertTrue(r["success"], r)
		self.assertEqual(r["data"]["phone"], "+914841234567")
		self.assertEqual(r["data"]["address_parts"]["city"], "Kochi")

		cust = make_customer(f"HM Link Cust {_n()}", f"+91 97477 {_n()}")
		form = call(customers.edit_form, self.manager, doctype="Customer", name=cust)["data"]
		keys = [f["key"] for f in (form["fields"] if isinstance(form, dict) else form)]
		self.assertEqual(keys[0], "hm_google_maps_url")
		u = call(customers.update_party, self.manager, doctype="Customer", name=cust,
				 values=json.dumps({"hm_google_maps_url": "https://maps.google.com/?cid=42"}))
		self.assertTrue(u["success"], u)
		self.assertEqual(frappe.db.get_value("Customer", cust, "hm_google_maps_url"), "https://maps.google.com/?cid=42")
		bad = call(customers.update_party, self.manager, doctype="Customer", name=cust, values=json.dumps({"hm_google_maps_url": "not a link"}))
		self.assertFalse(bad["success"])

	# ------------------------------------------------------------ calls on the right record

	def _sync(self, user, number, party=None, via_app=True, minutes_ago=30):
		when = (frappe.utils.now_datetime() - dt.timedelta(minutes=minutes_ago)).isoformat()
		row = {"key": f"k{_n()}{_n()}", "number": number, "started_at": when, "duration": 30, "direction": "outgoing", "via_app": via_app}
		if party:
			row.update({"party_doctype": party[0], "party": party[1]})
		r = call(calls.sync, user, calls=json.dumps([row]))
		self.assertTrue(r["success"], r)
		return frappe.db.get_value("Mobile Call Log", {"phone": psvc.normalize_phone(number)}, ["party_doctype", "party"], order_by="creation desc")

	def test_phone_link_to_a_record_without_that_number_is_ignored(self):
		wrong = make_lead(f"HM Wrong {_n()}", f"+91 97478 {_n()}", owner=self.sales)
		teammate = f"+91 97479 {_n()}"  # not on any record
		self.assertEqual(self._sync(self.sales, teammate, party=("CRM Lead", wrong)), (None, None))
		right = make_lead(f"HM Right {_n()}", f"+91 97480 {_n()}", owner=self.sales)
		num = frappe.db.get_value("CRM Lead", right, "mobile_no")
		self.assertEqual(self._sync(self.sales, num, party=("CRM Lead", wrong)), ("CRM Lead", right))

	def test_earlier_calls_link_when_number_is_added_later(self):
		number = f"+91 97481 {_n()}"
		self.assertEqual(self._sync(self.sales, number, minutes_ago=600), (None, None))  # unknown, called from app
		lead = make_lead(f"HM Later {_n()}", f"+91 97482 {_n()}", owner=self.sales)
		d = frappe.get_doc("CRM Lead", lead)
		d.mobile_no = psvc.normalize_phone(number)
		d.save(ignore_permissions=True)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"phone": psvc.normalize_phone(number)}, "party"), lead)
		# Same for a number added as a contact person.
		other = f"+91 97483 {_n()}"
		self._sync(self.sales, other, minutes_ago=500)
		call(customers.add_contact, self.sales, doctype="CRM Lead", name=lead, full_name="Second Person", phone=other)
		self.assertEqual(frappe.db.get_value("Mobile Call Log", {"phone": psvc.normalize_phone(other)}, "party"), lead)

	def test_repair_moves_wrongly_linked_calls(self):
		from hipersign_mobile.services import call_links

		wrong = make_lead(f"HM Rep {_n()}", f"+91 97484 {_n()}", owner=self.sales)
		number = psvc.normalize_phone(f"+91 97485 {_n()}")
		self._sync(self.sales, number)
		frappe.db.set_value("Mobile Call Log", {"phone": number}, {"party_doctype": "CRM Lead", "party": wrong})
		fixed = call_links.repair(days=5)
		self.assertGreaterEqual(fixed["Mobile Call Log"], 1)
		self.assertFalse(frappe.db.get_value("Mobile Call Log", {"phone": number}, "party"))
