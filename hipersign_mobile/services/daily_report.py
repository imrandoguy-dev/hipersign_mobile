"""Automatic daily work report.

For each employee and day: the work that was due that day - follow-ups, meetings, trials /
trainings (as salesperson or trainer), team tasks and development tasks - with what was done
and what was not, work finished that day that was due earlier, and the calls made against
the call target. Built live for the app; at the time set in Hipersign Mobile Settings it is
saved as a Hipersign Daily Report and sent to the employee (their own) and to the managers
(everyone's summary).
"""

from __future__ import annotations

import datetime as dt

import frappe
from frappe.utils import cint, get_datetime, get_time

from hipersign_mobile.services import permissions as perms
from hipersign_mobile.services import settings as hm_settings
from hipersign_mobile.services import timeutil

DOCTYPE = "Hipersign Daily Report"
OPEN_TASK = ("Backlog", "Todo", "In Progress")
OPEN_WORK = ("Open", "In Progress", "In Review")


def _local(value, tz) -> dt.datetime | None:
	if not value:
		return None
	return get_datetime(value).replace(tzinfo=timeutil.system_tz()).astimezone(tz).replace(tzinfo=None)


def _fmt_time(d: dt.datetime | None) -> str:
	return d.strftime("%I:%M %p").lstrip("0") if d else ""


def _party_name(doctype, name) -> str:
	if not doctype or not name:
		return ""
	from hipersign_mobile.services.party import party_summary

	try:
		return (party_summary(doctype, name) or {}).get("name") or name
	except Exception:
		return name


def build(user: str, day: dt.date) -> dict:
	from hipersign_mobile.services.activity_service import trainer_task_names
	from hipersign_mobile.services import call_targets

	tz = timeutil.user_tz(user)
	start, end = timeutil.user_day_bounds(day, day, user)
	items: list[dict] = []

	# Follow-ups / meetings / trials due that day (own, and trainings given as trainer).
	fields = ["name", "title", "status", "due_date", "hm_activity_type", "reference_doctype", "reference_docname",
		"hm_completed_at", "hm_trial_booking", "hm_outcome", "hm_end_datetime"]
	meta = frappe.get_meta("CRM Task")
	fields = [f for f in fields if f == "name" or meta.has_field(f)]
	due = frappe.get_all(
		"CRM Task",
		filters=[["assigned_to", "=", user], ["due_date", ">=", start], ["due_date", "<", end]],
		fields=fields, order_by="due_date asc", limit=300,
	)
	trainer = trainer_task_names(user, start, end)
	seen = {r.name for r in due}
	if trainer - seen:
		due += frappe.get_all(
			"CRM Task",
			filters=[["name", "in", list(trainer - seen)], ["due_date", ">=", start], ["due_date", "<", end]],
			fields=fields, limit=100,
		)
	# Finished that day but due on an earlier day.
	early = []
	if meta.has_field("hm_completed_at"):
		early = frappe.get_all(
			"CRM Task",
			filters=[["assigned_to", "=", user], ["status", "=", "Done"], ["hm_completed_at", ">=", start],
				["hm_completed_at", "<", end], ["due_date", "<", start]],
			fields=fields, limit=100,
		)
	for r, late in [(x, False) for x in due] + [(x, True) for x in early]:
		kind = r.get("hm_activity_type") or "Follow-up"
		if kind == "Trial":
			kind = "Trial / Training"
		at = _local(r.due_date, tz)
		if r.status == "Done":
			result = "Done" + (f" (was due {at.strftime('%d %b')})" if late and at else "")
		elif r.status == "Canceled":
			result = "Cancelled"
		else:
			result = "Not done"
		items.append({
			"kind": kind,
			"title": r.title or kind,
			"party": _party_name(r.reference_doctype, r.reference_docname),
			"at": _fmt_time(at) if not late else (at.strftime("%d %b") if at else ""),
			"result": result,
			"done": r.status == "Done",
			"open": r.status in OPEN_TASK,
			"reference_doctype": "CRM Task",
			"reference_name": str(r.name),
		})

	# Team tasks and development tasks: due that day, finished that day, or still open and late.
	from hipersign_mobile.services import development as dev

	for k in dev.KINDS.values():
		if not frappe.db.table_exists(k.doctype):
			continue
		label = "Development" if k.doctype == dev.DOCTYPE else "Task"
		rows = frappe.get_all(
			k.doctype,
			filters=[[k.person, "=", user]],
			or_filters=[
				["deadline", "between", [start, end - dt.timedelta(seconds=1)]],
				["completed_on", "between", [start, end - dt.timedelta(seconds=1)]],
			],
			fields=["name", "title", "status", "deadline", "completed_on"] + (["team"] if k.doctype == dev.TEAM_DOCTYPE else []),
			limit=200,
		)
		rows += frappe.get_all(
			k.doctype,
			filters=[[k.person, "=", user], ["status", "in", OPEN_WORK], ["deadline", "<", start]],
			fields=["name", "title", "status", "deadline", "completed_on"] + (["team"] if k.doctype == dev.TEAM_DOCTYPE else []),
			limit=100,
		)
		done_seen = set()
		for r in rows:
			if r.name in done_seen:
				continue
			done_seen.add(r.name)
			deadline = _local(r.deadline, tz)
			if r.status == "Done":
				result = "Done"
			elif r.status == "Cancelled":
				result = "Cancelled"
			elif deadline and deadline.date() < day:
				result = f"Not done - overdue since {deadline.strftime('%d %b')}"
			else:
				result = "Not done" if r.status == "Open" else f"Not done ({r.status.lower()})"
			items.append({
				"kind": (r.get("team") or label) if label == "Task" else label,
				"title": r.title,
				"party": "",
				"at": _fmt_time(deadline) if deadline and deadline.date() == day else (deadline.strftime("%d %b") if deadline else ""),
				"result": result,
				"done": r.status == "Done",
				"open": r.status in OPEN_WORK,
				"reference_doctype": k.doctype,
				"reference_name": r.name,
			})

	timeline = build_timeline(user, day, start, end, tz, due, items)

	st = call_targets.call_stats(user, start, end)
	made, connected = st.made, st.connected
	meetings = call_targets.meetings_assigned(user, start, end)
	from hipersign_mobile.api.calls import not_reached_count

	new_not_reached = not_reached_count(user, start, end, new_only=True)
	from hipersign_mobile.services import conversions

	deals = conversions.deals_made(user, start, end)
	to_meetings = conversions.followups_to_meetings(user, start, end)
	target = call_targets.target_for(user)
	done = sum(1 for i in items if i["done"])
	not_done = sum(1 for i in items if i["open"])
	return {
		"user": user,
		"name": frappe.utils.get_fullname(user),
		"date": str(day),
		"items": items,
		"done": done,
		"not_done": not_done,
		"cancelled": sum(1 for i in items if i["result"] == "Cancelled"),
		"calls_made": made,
		"calls_connected": connected,
		"new_connected": st.new_connected,
		"new_not_reached": new_not_reached,
		"meetings_assigned": meetings,
		"deals_new": len(deals),
		"deals": deals,
		"followups_to_meetings": len(to_meetings),
		"followup_meetings": to_meetings,
		"meeting_target": cint(target.get("meeting_target")) if target else None,
		"call_target": cint(target.daily_target) if target else None,
		# What counts towards the target, the way it is set in ERP (e.g. only new connected calls).
		"call_counted": _counted(st, target),
		"call_unit": call_targets.count_unit(bool(cint(target.get("count_connected_only"))), bool(cint(target.get("count_new_only")))) if target else "calls",
		"timeline": timeline,
	}


# ---------------------------------------------------------------- the day as a line: busy / free

DEFAULT_MINUTES = {"Meeting": 60, "Trial": 60, "Follow-up": 15}
CALL_WRAP = 2  # minutes after a call (notes, dialling the next one)


def _mins(d: dt.datetime) -> int:
	return d.hour * 60 + d.minute


def _hhmm(m: int) -> str:
	return _fmt_time(dt.datetime.combine(dt.date.today(), dt.time(min(m, 1439) // 60, min(m, 1439) % 60)))


def _counted(st, target) -> int:
	if not target:
		return st.made
	c, n = cint(target.get("count_connected_only")), cint(target.get("count_new_only"))
	return (st.new_connected if c else st.new) if n else (st.connected if c else st.made)


def _dur(m: int) -> str:
	h, mm = divmod(int(m), 60)
	return f"{h}h {mm}m" if h and mm else (f"{h}h" if h else f"{mm}m")


def attendance(user: str, day: dt.date, start, end, tz) -> dict:
	"""First check-in and last check-out of the day (minutes from local midnight), from
	Employee Checkin. Punches without IN/OUT: first = in, last = out (if there are two or more)."""
	out = {"in": None, "out": None}
	if not frappe.db.table_exists("Employee Checkin") or not frappe.db.table_exists("Employee"):
		return out
	emp = frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "name")
	if not emp:
		return out
	logs = frappe.db.sql(
		"select time, log_type from `tabEmployee Checkin` where employee=%s and time>=%s and time<%s order by time asc",
		(emp, start, end),
		as_dict=True,
	)
	if not logs:
		return out
	ins = [l for l in logs if l.log_type == "IN"] or ([logs[0]] if not any(l.log_type == "OUT" for l in logs) else [])
	outs = [l for l in logs if l.log_type == "OUT"] or ([logs[-1]] if len(logs) > 1 and not any(l.log_type for l in logs) else [])
	if ins:
		out["in"] = _mins(_local(ins[0].time, tz))
	if outs:
		last = _local(outs[-1].time, tz)
		if last.date() == day:
			out["out"] = _mins(last)
	return out


def build_timeline(user: str, day: dt.date, start, end, tz, tasks: list, items: list) -> dict:
	"""Work hours of the day with what filled them (meetings, follow-ups, trainings, calls) and
	the free gaps in between. Minutes are from local midnight."""
	from hipersign_mobile.services import call_targets

	t = call_targets.target_for(user)
	ws = get_time((t.work_start if t else None) or "09:30:00")
	we = get_time((t.work_end if t else None) or "18:30:00")
	gap = cint(t.idle_minutes) if t and t.get("idle_minutes") else 0
	gap = gap if gap > 0 else 20  # shorter gaps are not counted as free time
	w0, w1 = ws.hour * 60 + ws.minute, we.hour * 60 + we.minute
	now_local = dt.datetime.now(tz).replace(tzinfo=None)

	# The real working time when the person checked in / out (Employee Checkin); else work hours.
	att = attendance(user, day, start, end, tz)
	source = "work hours"
	if att["in"] is not None:
		source = "check-in"
		w0 = att["in"]
		if att["out"] is not None and att["out"] > w0:
			w1 = att["out"]
		elif day == now_local.date():
			w1 = max(w0, _mins(now_local))  # still at work
		# a past day with only a check-in keeps the usual end time

	blocks = []
	for r in tasks:
		if r.status == "Canceled" or not r.due_date:
			continue
		a = _local(r.due_date, tz)
		if not a or a.date() != day:
			continue
		kind = r.get("hm_activity_type") or "Follow-up"
		b = _local(r.get("hm_end_datetime"), tz) if r.get("hm_end_datetime") else None
		f, to = _mins(a), (_mins(b) if b and b.date() == day and b > a else _mins(a) + DEFAULT_MINUTES.get(kind, 15))
		label = r.title or kind
		blocks.append({"kind": kind.lower().replace("-", ""), "from_min": f, "to_min": min(to, 1440), "label": label,
			"done": r.status == "Done"})

	calls = []
	for c in frappe.get_all(
		"Mobile Call Log",
		filters=[["caller", "=", user], ["call_datetime", ">=", start], ["call_datetime", "<", end]],
		fields=["call_datetime", "connected", "duration_seconds", "direction", "party_name", "phone"],
		order_by="call_datetime asc",
		limit=2000,
	):
		a = _local(c.call_datetime, tz)
		m = _mins(a)
		dur = cint(c.duration_seconds)
		calls.append({"at_min": m, "at": _fmt_time(a), "connected": bool(cint(c.connected)), "seconds": dur,
			"incoming": c.direction in ("Incoming", "Missed"), "who": c.party_name or c.phone or ""})

	# Lunch break (App Settings) is neither busy nor free.
	from hipersign_mobile.services import settings as hm_settings

	cfg = hm_settings.get()
	lunch = None
	if cfg.get("lunch_break_start") and cfg.get("lunch_break_end"):
		ls, le = get_time(cfg.lunch_break_start), get_time(cfg.lunch_break_end)
		lunch = (ls.hour * 60 + ls.minute, le.hour * 60 + le.minute)
		if lunch[1] <= lunch[0]:
			lunch = None

	# Busy = tasks + calls (each call: its length + a little wrap-up).
	spans = [(b["from_min"], b["to_min"]) for b in blocks]
	spans += [(c["at_min"], c["at_min"] + max(1, -(-c["seconds"] // 60)) + CALL_WRAP) for c in calls]
	spans.sort()
	merged = []
	for f, to in spans:
		if merged and f <= merged[-1][1]:
			merged[-1][1] = max(merged[-1][1], to)
		else:
			merged.append([f, to])

	lo = min([w0] + [f for f, _ in merged])
	hi = max([w1] + [to for _, to in merged])
	until = hi if day < now_local.date() else (min(hi, max(lo, _mins(now_local))) if day == now_local.date() else lo)

	# Free = gaps inside work hours (and only up to now, for today).
	free = []
	cursor = w0
	# Lunch counts as "taken" so it splits / trims free gaps.
	taken = sorted(merged + ([[lunch[0], lunch[1]]] if lunch else []))
	for f, to in taken + [[w1, w1]]:
		f2, to2 = max(f, w0), min(to, w1)
		end_gap = min(f2, until, w1)
		if end_gap - cursor >= gap:
			free.append({"from_min": cursor, "to_min": end_gap, "from": _hhmm(cursor), "to": _hhmm(end_gap), "minutes": end_gap - cursor})
		cursor = max(cursor, to2)
	busy = sum(max(0, min(to, w1, until) - max(f, w0)) for f, to in merged)

	for b in blocks:
		b["from"], b["to"] = _hhmm(b["from_min"]), _hhmm(b["to_min"])
	marks = []
	for i in items:  # tasks / development finished that day: a mark at the time
		if i["done"] and i["reference_doctype"] in ("Team Task", "Development Task"):
			when = frappe.db.get_value(i["reference_doctype"], i["reference_name"], "completed_on")
			w = _local(when, tz) if when else None
			if w and w.date() == day:
				marks.append({"at_min": _mins(w), "at": _fmt_time(w), "label": f"{i['kind']}: {i['title']} done"})
	made = [c for c in calls if not c["incoming"]]
	incoming = [c for c in calls if c["incoming"]]
	connected = sum(1 for c in made if c["connected"])
	at_work = max(0, min(w1, until) - w0) if until > w0 else 0
	if lunch:  # time at work without the lunch break
		at_work -= max(0, min(lunch[1], w1, until) - max(lunch[0], w0))
	summary = None
	if calls:
		summary = f"{len(made)} call{'s' if len(made) != 1 else ''}, {connected} connected in {_dur(at_work)}"
		if len(made) > 1:
			summary += f" (calling {made[0]['at']} - {made[-1]['at']})"
		if incoming:
			got = sum(1 for c in incoming if c["connected"])
			summary += f" · +{got} incoming" + (f", {len(incoming) - got} missed" if len(incoming) > got else "")
	return {
		"source": source,
		"check_in": _hhmm(att["in"]) if att["in"] is not None else None,
		"check_out": _hhmm(att["out"]) if att["out"] is not None else None,
		"at_work_minutes": at_work,
		"calls_summary": summary,
		"calls_connected": connected,
		"lunch": {"from_min": lunch[0], "to_min": lunch[1], "from": _hhmm(lunch[0]), "to": _hhmm(lunch[1])} if lunch else None,
		"start_min": lo, "end_min": hi, "work_start_min": w0, "work_end_min": w1,
		"start": _hhmm(lo), "end": _hhmm(hi), "until_min": until,
		"blocks": blocks, "calls": calls, "marks": marks, "free": free,
		"busy_minutes": busy, "free_minutes": sum(f["minutes"] for f in free),
		"longest_free": max((f["minutes"] for f in free), default=0), "min_gap": gap,
	}


def has_content(r: dict) -> bool:
	return bool(r["items"] or r["calls_made"] or r.get("meetings_assigned") or r.get("deals_new"))


def employees() -> list[str]:
	"""Everyone the report is for: app users (any Hipersign role) and active employees with a login."""
	users = set(frappe.get_all("Has Role", filters={"role": ["in", perms.MOBILE_ROLES], "parenttype": "User"}, pluck="parent"))
	if frappe.db.table_exists("Employee"):
		users |= {u for u in frappe.get_all("Employee", filters={"status": "Active", "user_id": ["is", "set"]}, pluck="user_id") if u}
	return frappe.get_all(
		"User", filters={"name": ["in", list(users - {"Administrator", "Guest"}) or [""]], "enabled": 1}, pluck="name",
		order_by="full_name asc",
	)


def save(r: dict) -> str:
	name = frappe.db.get_value(DOCTYPE, {"user": r["user"], "report_date": r["date"]}, "name")
	doc = frappe.get_doc(DOCTYPE, name) if name else frappe.new_doc(DOCTYPE)
	apply_auto(doc, r)
	doc.flags.ignore_permissions = True
	doc.flags.auto_filled = True
	doc.save() if name else doc.insert()
	return doc.name


def apply_auto(doc, r: dict) -> None:
	"""Put the automatic part of the day (counts + due work) on the saved report.
	The employee's own written part (work done, sites, status) is never touched here."""
	doc.update({
		"user": r["user"],
		"user_name": r["name"],
		"report_date": r["date"],
		"done_count": r["done"],
		"not_done_count": r["not_done"],
		"calls_made": r["calls_made"],
		"calls_connected": r["calls_connected"],
		"new_connected": r.get("new_connected") or 0,
		"meetings_assigned": r.get("meetings_assigned") or 0,
		"call_target": r["call_target"] or 0,
	})
	doc.set("items", [])
	for i in r["items"]:
		doc.append("items", {k: i[k] for k in ("kind", "title", "party", "at", "result", "reference_doctype", "reference_name")})


# ---------------------------------------------------------------- the employee's written report

MAX_SITES = 20


def written(user: str, day) -> dict | None:
	"""The report the employee wrote for that day (app or ERP), or None."""
	name = frappe.db.get_value(DOCTYPE, {"user": user, "report_date": day}, "name")
	if not name:
		return None
	doc = frappe.get_doc(DOCTYPE, name)
	if not (doc.work_done or doc.sites or doc.report_status == "Submitted"):
		return None  # only the evening's automatic copy
	return written_dict(doc)


def written_dict(doc) -> dict:
	return {
		"id": doc.name,
		"status": doc.report_status or "Draft",
		"submitted_on": timeutil.to_iso(doc.submitted_on) if doc.submitted_on else None,
		"work_done": doc.work_done or "",
		"sites": [
			{
				"site": s.site_name,
				"from": str(s.from_time)[:5] if s.from_time else None,
				"to": str(s.to_time)[:5] if s.to_time else None,
				"work_done": s.work_done or "",
			}
			for s in doc.sites
		],
		"updated": timeutil.to_iso(doc.modified),
	}


def _clean_time(v):
	v = str(v or "").strip()
	if not v:
		return None
	try:
		return get_time(v).strftime("%H:%M:%S")
	except Exception:
		raise frappe.ValidationError(f"{v} is not a time (use HH:MM).")


def save_written(user: str, day: dt.date, work_done: str | None, sites: list, submit: bool) -> dict:
	"""Create / update the employee's own report for the day from the app."""
	if not isinstance(sites, list):
		raise frappe.ValidationError("sites must be a list.")
	if len(sites) > MAX_SITES:
		raise frappe.ValidationError(f"At most {MAX_SITES} sites in one report.")
	name = frappe.db.get_value(DOCTYPE, {"user": user, "report_date": day}, "name")
	doc = frappe.get_doc(DOCTYPE, name) if name else frappe.new_doc(DOCTYPE)
	if not name:
		doc.user = user
		doc.report_date = day
	doc.work_done = (work_done or "").strip()[:20000]
	doc.set("sites", [])
	for s in sites:
		if not isinstance(s, dict):
			continue
		site, work = str(s.get("site") or "").strip()[:140], str(s.get("work_done") or "").strip()[:5000]
		if not site and not work:
			continue
		if not site:
			raise frappe.ValidationError("Give each site a name.")
		if not work:
			raise frappe.ValidationError(f"Write the work done at {site}.")
		doc.append("sites", {"site_name": site, "work_done": work, "from_time": _clean_time(s.get("from")), "to_time": _clean_time(s.get("to"))})
	if submit:
		doc.report_status = "Submitted"
	elif not doc.report_status:
		doc.report_status = "Draft"
	doc.flags.ignore_permissions = True  # the API already checked it is the user's own report
	doc.flags.from_app = True
	doc.save() if name else doc.insert()
	return written_dict(doc)


def site_names(limit: int = 60) -> list[str]:
	"""Site names used before (newest first), so the same site is typed the same way."""
	rows = frappe.get_all(
		"Hipersign Daily Report Site", fields=["site_name", {"MAX": "creation", "as": "last"}],
		group_by="site_name", order_by="last desc", limit=limit,
	)
	return [r.site_name for r in rows if r.site_name]


def summary_line(r: dict) -> str:
	parts = [f"{r['done']} done", f"{r['not_done']} not done"]
	if r["calls_made"] or r["call_target"]:
		parts.append(f"{r['calls_made']} calls ({r.get('new_connected') or 0} new connected, {r.get('new_not_reached') or 0} new not reached)")
	if r.get("meetings_assigned") or r.get("meeting_target"):
		parts.append(f"{r.get('meetings_assigned') or 0} meetings assigned" + (f" / {r['meeting_target']}" if r.get("meeting_target") else ""))
	return " · ".join(parts)


def process(now: dt.datetime | None = None):
	"""Every minute: at the report time, save and send the day's reports (once a day)."""
	s = hm_settings.get()
	if not cint(s.get("enable_daily_report")) or not frappe.db.table_exists(DOCTYPE):
		return
	try:
		at = get_time(s.get("daily_report_time") or "18:30:00")
	except Exception:
		at = dt.time(18, 30)
	now = now or timeutil.now_system()
	if not (dt.datetime.combine(now.date(), at) <= now < dt.datetime.combine(now.date(), at) + dt.timedelta(minutes=15)):
		return
	day = now.date()
	key = f"hipersign_mobile:daily_report:{day}"
	if frappe.cache.get_value(key):
		return
	frappe.cache.set_value(key, 1, expires_in_sec=6 * 3600)
	send_all(day)


def send_all(day: dt.date):
	from hipersign_mobile.notifications import queue

	reports = []
	for user in employees():
		try:
			r = build(user, day)
		except Exception:
			frappe.log_error(title=f"Hipersign daily report: {user}")
			continue
		if not has_content(r) and not frappe.db.exists(DOCTYPE, {"user": user, "report_date": day}):
			continue
		name = save(r)
		reports.append((r, name))
		queue.enqueue(
			user, "Daily Report", f"Your day - {day.strftime('%d %b')}", summary_line(r),
			dedup_key=f"dr:{day}:{user}", reference_doctype=DOCTYPE, reference_name=name,
		)
	if not reports:
		return
	managers = {
		u for u in frappe.get_all("Has Role", filters={"role": ["in", (perms.ROLE_MANAGER, perms.ROLE_CEO, perms.ROLE_HR)], "parenttype": "User"}, pluck="parent")
	}
	done = sum(r["done"] for r, _ in reports)
	not_done = sum(r["not_done"] for r, _ in reports)
	behind = [r["name"] for r, _ in reports if r["not_done"]]
	body = f"{len(reports)} people · {done} done · {not_done} not done"
	if behind:
		body += " · pending: " + ", ".join(behind[:5]) + ("..." if len(behind) > 5 else "")
	for m in managers:
		if not frappe.db.get_value("User", m, "enabled"):
			continue
		queue.enqueue(
			m, "Daily Report", f"Team report - {day.strftime('%d %b')}", body,
			dedup_key=f"dr-team:{day}:{m}", reference_doctype=DOCTYPE, reference_name=None,
		)
	frappe.db.commit()
