"""TIUE timetable website and Telegram bot.

Reads the public EduPage timetable, serves it as a small website (Flask) and
notifies Telegram subscribers when their group's timetable changes.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import http.client
import json
import logging
import os
import re
import secrets
import sqlite3
import socket
import tempfile
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener, urlopen
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from flask import Flask, Response, jsonify, request, send_from_directory


EDUPAGE_HOST = "https://tiue.edupage.org"
EDUPAGE_TIMETABLE_URL = f"{EDUPAGE_HOST}/timetable/"
LOCAL_TIMEZONE = ZoneInfo("Asia/Tashkent")
LOG = logging.getLogger("tiue_schedule")


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
	def connect(self) -> None:
		addresses = socket.getaddrinfo(self.host, self.port, socket.AF_INET, socket.SOCK_STREAM)
		last_error: OSError | None = None
		for family, socket_type, protocol, _, address in addresses:
			connection = socket.socket(family, socket_type, protocol)
			try:
				connection.settimeout(self.timeout)
				if self.source_address:
					connection.bind(self.source_address)
				connection.connect(address)
				if self._tunnel_host:
					self.sock = connection
					self._tunnel()
					connection = self.sock
				self.sock = self._context.wrap_socket(
					connection,
					server_hostname=self._tunnel_host or self.host,
				)
				return
			except OSError as error:
				last_error = error
				connection.close()
		if last_error:
			raise last_error
		raise OSError(f"No IPv4 address found for {self.host}")


class _IPv4HTTPSHandler(HTTPSHandler):
	def https_open(self, request: Request):
		return self.do_open(
			_IPv4HTTPSConnection,
			request,
			context=self._context,
			check_hostname=self._check_hostname,
		)


_EDUPAGE_OPENER = build_opener(_IPv4HTTPSHandler())


SUBJECT_TRANSLATIONS = {
	"academic english and study skills": "Академический английский и навыки учебной деятельности",
	"academic writing": "Академическое письмо",
	"advanced computer networks": "Расширенные компьютерные сети",
	"advanced data analytics": "Продвинутая аналитика данных",
	"akademik yozish va tadqiqot qobiliyatlari 10": "Академическое письмо и исследовательские навыки 10",
	"akademik yozuv va tadqiqot ko'nikmalari 10": "Академическое письмо и исследовательские навыки 10",
	"axborot texnologiyalari va raqamli savodxonlik": "Информационные технологии и цифровая грамотность",
	"axborot xavfsizligi asoslari": "Основы информационной безопасности",
	"axborotni uzatish tarmoqlari va tizimlari": "Сети и системы передачи информации",
	"bilimlarni baholash strategiyalari va usullarini ishlab chiqish 10": "Разработка стратегий и методов оценки знаний 10",
	"biznes samaradorligini o'lchash": "Измерение эффективности бизнеса",
	"biznes start-up: bozorga chiqish konsepsiyasi 10": "Бизнес-стартап: концепция выхода на рынок 10",
	"biznesda tadqiqot usullari": "Методы исследования в бизнесе",
	"boshqaruv hisobi 10": "Управленческий учет 10",
	"business law for managers": "Бизнес-право для менеджеров",
	"business operations": "Операционная деятельность бизнеса",
	"buyumlar interneti va robototexnika": "Интернет вещей и робототехника",
	"communication in business": "Деловая коммуникация",
	"dasturiy ta'minotni ishlab chiqish asoslari 10": "Основы разработки программного обеспечения 10",
	"dasturlash asoslari": "Основы программирования",
	"ehtimollar nazariyasi va matematik statistika": "Теория вероятностей и математическая статистика",
	"elektron tijorat va mobil ilovalarni ishlab chiqish 10": "Электронная коммерция и разработка мобильных приложений 10",
	"ethical hacking 10": "Этичный хакинг 10",
	"foundation computing": "Основы информатики",
	"foundation mathematics": "Основы математики",
	"global moliya va strategiya": "Глобальные финансы и стратегия",
	"it uchun matematik usullar": "Математические методы в ИТ",
	"ilg'or kompyuter tadqiqot usullari": "Современные методы компьютерных исследований",
	"ilmiy tadqiqot metodologiyasi": "Методология научного исследования",
	"ingliz tilining nazariy fonetikasi": "Теоретическая фонетика английского языка",
	"ingliz tilining nazariy grammatikasi": "Теоретическая грамматика английского языка",
	"inklyuziv ta'lim. gospital pedagogika": "Инклюзивное образование. Госпитальная педагогика",
	"innovatsiyalar va loyihalarni boshqarish": "Управление инновациями и проектами",
	"inson resurslarini boshqarish 10": "Управление человеческими ресурсами 10",
	"investitsion tahlil": "Инвестиционный анализ",
	"kasbiy ma'naviat": "Профессиональная этика",
	"kengaytirilgan kompyuter tarmoqlari": "Расширенные компьютерные сети",
	"korporativ hisobot": "Корпоративная отчетность",
	"korporativ va biznes huquqi": "Корпоративное и бизнес-право",
	"korxonalar xo'jalik faoliyati": "Хозяйственная деятельность предприятий",
	"loyihalar boshqaruvi": "Управление проектами",
	"ma'lumoilar bazasi asoslari 10": "Основы баз данных 10",
	"ma'lumotlar ilmi asoslari": "Основы науки о данных",
	"management information systems 2": "Информационные системы управления 2",
	"marketing for managers": "Маркетинг для менеджеров",
	"marketingga kirish": "Введение в маркетинг",
	"matematik tahlil 1": "Математический анализ 1",
	"matematika asoslari": "Основы математики",
	"moliyaviy boshqaruv": "Финансовый менеджмент",
	"moliyaviy hisob tamoyillari": "Принципы финансового учета",
	"o'zbekistonning eng yangi tarixi 10": "Новейшая история Узбекистана 10",
	"pedagogikaning pragmatik aspektlari": "Прагматические аспекты педагогики",
	"qimmatli moliyaviy qog'ozlarning bozorlari": "Рынки ценных бумаг",
	"rus tili fonetikasi": "Фонетика русского языка",
	"rus tili ritorikasi": "Риторика русского языка",
	"ta'lim tashkilotida yetakchilik": "Лидерство в образовательной организации",
	"ta'limda menejment nazariyasi": "Теория управления в образовании",
	"ta'limda menejment o'qitish metodikasi": "Методика преподавания менеджмента в образовании",
	"tarbiya fanini o'qitish metodikasi": "Методика преподавания предмета воспитания",
	"the management of human resources": "Управление человеческими ресурсами",
	"til tarixi 10": "История языка 10",
	"tilshunoslikga kirish 10": "Введение в языкознание 10",
	"veb-loyiha yaratish 10": "Создание веб-проекта 10",
	"web va multimedia texnologiyalari": "Веб- и мультимедийные технологии",
	"yangi o'zbekiston taraqqiyot strategiyasida ta'lim tizimidagi islohotlar": "Реформы системы образования в Стратегии развития Нового Узбекистана",
	"yetakchilik va jamoalarni boshqarish": "Лидерство и управление командами",
}


@dataclass(frozen=True)
class ScheduleSnapshot:
	timetable_id: str
	timetable_name: str
	groups: list[dict[str, str]]
	days: list[str]
	schedules: dict[str, list[list[dict[str, str]]]]
	signatures: dict[str, str]


def clean(text: str) -> str:
	return re.sub(r"\s+", " ", text).strip()


def translate_subject(subject_name: str) -> str:
	subject_name = clean(subject_name)
	match = re.search(r"\s*\((lecture|seminar|L|S)\)$", subject_name, re.IGNORECASE)
	if match:
		base = subject_name[:match.start()].rstrip()
		format_suffix = "лекция" if match.group(1).casefold() in {"lecture", "l"} else "семинар"
	else:
		base = subject_name
		format_suffix = ""

	subject_key = base.casefold()
	for apostrophe in ("’", "‘", "ʻ", "ʼ"):
		subject_key = subject_key.replace(apostrophe, "'")
	translation = SUBJECT_TRANSLATIONS.get(subject_key)
	if translation is None:
		if not any("\u0400" <= character <= "\u04ff" for character in base):
			LOG.warning("No Russian translation configured for timetable subject %r", base)
		translation = base
	if format_suffix:
		return f"{translation} ({format_suffix})"
	return translation


def _api_post(endpoint: str, function: str, args: list[object], timeout: float = 20) -> dict[str, Any]:
	body = json.dumps({"__args": args, "__gsh": "00000000"}).encode("utf-8")
	request = Request(
		f"{EDUPAGE_HOST}{endpoint}?__func={function}",
		data=body,
		headers={
			"Accept": "application/json",
			"Content-Type": "application/json",
			"User-Agent": "TIUEScheduleBot/1.0",
		},
	)
	try:
		with _EDUPAGE_OPENER.open(request, timeout=timeout) as response:
			payload = json.loads(response.read().decode("utf-8"))
	except HTTPError as error:
		raise RuntimeError(f"EduPage returned HTTP {error.code} for {function}") from error
	except URLError as error:
		raise RuntimeError(f"Could not reach EduPage for {function}: {error.reason}") from error
	except json.JSONDecodeError as error:
		raise RuntimeError(f"EduPage returned invalid JSON for {function}") from error

	result = payload.get("r") if isinstance(payload, dict) else None
	if not isinstance(result, dict):
		raise RuntimeError(f"EduPage response for {function} did not contain schedule data")
	return result


def _school_year() -> int:
	configured_year = os.environ.get("EDUPAGE_YEAR")
	if configured_year:
		try:
			return int(configured_year)
		except ValueError as error:
			raise ValueError("EDUPAGE_YEAR must be an integer") from error

	now = datetime.now(LOCAL_TIMEZONE)
	return now.year if now.month >= 8 else now.year - 1


def _data_tables(raw: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
	dbi = raw.get("dbiAccessorRes")
	if not isinstance(dbi, dict) or not isinstance(dbi.get("tables"), list):
		raise RuntimeError("EduPage response did not include timetable tables")

	tables: dict[str, list[dict[str, Any]]] = {}
	for table in dbi["tables"]:
		if not isinstance(table, dict) or not isinstance(table.get("id"), str):
			continue
		rows = table.get("data_rows", [])
		if isinstance(rows, list):
			tables[table["id"]] = [row for row in rows if isinstance(row, dict)]
	return tables


def build_schedule_snapshot(
	tables: dict[str, list[dict[str, Any]]],
	timetable_id: str,
	timetable_name: str,
) -> ScheduleSnapshot:
	def indexed(table_name: str, field: str = "id") -> dict[str, dict[str, Any]]:
		return {
			str(row[field]): row
			for row in tables.get(table_name, [])
			if row.get(field) is not None
		}

	class_rows = tables.get("classes", [])
	groups = [
		{"id": str(row["id"]), "name": clean(str(row.get("name") or row.get("short") or ""))}
		for row in class_rows
		if row.get("id") is not None and clean(str(row.get("name") or row.get("short") or ""))
	]
	if not groups:
		raise RuntimeError("The EduPage timetable did not contain any named groups")

	days = [
		clean(str(row.get("name") or row.get("short") or ""))
		for row in tables.get("days", [])
	]
	if not days:
		raise RuntimeError("The EduPage timetable did not contain any teaching days")

	subjects = indexed("subjects")
	teachers = indexed("teachers")
	classrooms = indexed("classrooms")
	group_rows = indexed("groups")
	period_rows = tables.get("periods", [])
	period_by_number = {
		str(row.get("period")): row
		for row in period_rows
		if row.get("period") is not None
	}
	lessons = indexed("lessons")
	cards_by_lesson: dict[str, list[dict[str, Any]]] = {}
	for card in tables.get("cards", []):
		lesson_id = card.get("lessonid")
		if lesson_id is not None:
			cards_by_lesson.setdefault(str(lesson_id), []).append(card)

	schedules: dict[str, list[list[dict[str, str]]]] = {
		group["id"]: [[] for _ in days] for group in groups
	}
	period_order: dict[str, int] = {}
	for period_index, row in enumerate(period_rows):
		if row.get("period") is not None:
			period_order[str(row["period"])] = period_index

	for group in groups:
		for lesson in lessons.values():
			class_ids = lesson.get("classids")
			if not isinstance(class_ids, list) or group["id"] not in {str(value) for value in class_ids}:
				continue

			for card in cards_by_lesson.get(str(lesson.get("id")), []):
				day_bits = str(card.get("days") or "")
				period_id = str(card.get("period") or "")
				period = period_by_number.get(period_id, {})
				subject = subjects.get(str(lesson.get("subjectid")), {})
				teacher_ids = lesson.get("teacherids")
				room_ids = card.get("classroomids")
				group_ids = lesson.get("groupids")

				teacher_ids = teacher_ids if isinstance(teacher_ids, list) else []
				room_ids = room_ids if isinstance(room_ids, list) else []
				group_ids = group_ids if isinstance(group_ids, list) else []
				teacher_names = [
					clean(str(teachers.get(str(teacher_id), {}).get("name") or teachers.get(str(teacher_id), {}).get("short") or ""))
					for teacher_id in teacher_ids
				]
				room_names = [
					clean(str(classrooms.get(str(room_id), {}).get("name") or classrooms.get(str(room_id), {}).get("short") or ""))
					for room_id in room_ids
				]
				group_names = [
					clean(str(group_rows.get(str(group_id), {}).get("name") or ""))
					for group_id in group_ids
					if not group_rows.get(str(group_id), {}).get("entireclass")
				]
				group_names = [name for name in group_names if name and name != group["name"]]

				item = {
					"period": clean(str(period.get("name") or period_id)),
					"start": clean(str(period.get("starttime") or "")),
					"end": clean(str(period.get("endtime") or "")),
					"subject": clean(str(subject.get("name") or subject.get("short") or "Занятие")),
					"teacher": ", ".join(name for name in teacher_names if name),
					"room": ", ".join(name for name in room_names if name),
					"group": ", ".join(group_names),
					"weeks": str(card.get("weeks") or ""),
					"_sort": str(period_order.get(period_id, 9999)).zfill(5),
				}

				for day_index, bit in enumerate(day_bits):
					if bit == "1" and day_index < len(days):
						schedules[group["id"]][day_index].append(item.copy())

	for group_days in schedules.values():
		for lessons_for_day in group_days:
			lessons_for_day.sort(key=lambda item: (item["_sort"], item["subject"]))
			for item in lessons_for_day:
				item.pop("_sort", None)

	signatures = {
		group_id: hashlib.sha256(
			json.dumps(
				{"timetable_id": timetable_id, "lessons": group_days},
				sort_keys=True,
				ensure_ascii=False,
			).encode("utf-8")
		).hexdigest()
		for group_id, group_days in schedules.items()
	}
	for group_days in schedules.values():
		for lessons_for_day in group_days:
			for item in lessons_for_day:
				item["subject"] = translate_subject(item["subject"])
	groups.sort(key=lambda group: group["name"].casefold())
	return ScheduleSnapshot(
		timetable_id=timetable_id,
		timetable_name=timetable_name,
		groups=groups,
		days=days,
		schedules=schedules,
		signatures=signatures,
	)


def fetch_current_schedule() -> ScheduleSnapshot:
	year = _school_year()
	viewer = _api_post("/timetable/server/ttviewer.js", "getTTViewerData", [None, year])
	regular = viewer.get("regular")
	if not isinstance(regular, dict) or not isinstance(regular.get("timetables"), list):
		raise RuntimeError("EduPage did not list any regular timetables")

	available = [
		row for row in regular["timetables"]
		if isinstance(row, dict) and not row.get("hidden")
	]
	if not available:
		raise RuntimeError("EduPage did not publish a visible regular timetable")

	default_id = regular.get("default_num")
	selected = next(
		(row for row in available if str(row.get("tt_num")) == str(default_id)),
		None,
	)
	if selected is None:
		raise RuntimeError("EduPage's default timetable is not in the published timetable list")

	timetable_id = str(selected.get("tt_num"))
	timetable_name = clean(str(selected.get("text") or f"Расписание {timetable_id}"))
	regular_data = _api_post(
		"/timetable/server/regulartt.js",
		"regularttGetData",
		[None, timetable_id],
	)
	return build_schedule_snapshot(_data_tables(regular_data), timetable_id, timetable_name)


_WEEKDAY_PREFIXES = (
	("понедель", "dushan", "monday", "mon"),
	("вторник", "seshan", "tuesday", "tue"),
	("сред", "chorshan", "wednesday", "wed"),
	("четверг", "payshan", "thursday", "thu"),
	("пятниц", "juma", "friday", "fri"),
	("суббот", "shanba", "saturday", "sat"),
	("воскрес", "yakshan", "sunday", "sun"),
)


def _weekday_index(day_name: str, fallback: int) -> int:
	normalized = clean(day_name).casefold()
	for index, prefixes in enumerate(_WEEKDAY_PREFIXES):
		if normalized.startswith(prefixes):
			return index
	return fallback if 0 <= fallback < 7 else -1


def _ical_escape(value: str) -> str:
	return (
		value.replace("\\", "\\\\")
		.replace("\r\n", "\\n")
		.replace("\n", "\\n")
		.replace("\r", "\\n")
		.replace(",", "\\,")
		.replace(";", "\\;")
	)


def _ical_fold(line: str) -> list[str]:
	parts: list[str] = []
	current = ""
	for character in line:
		if current and len((current + character).encode("utf-8")) > 75:
			parts.append(current)
			current = " " + character
		else:
			current += character
	if current:
		parts.append(current)
	return parts


def build_calendar_ics(snapshot: ScheduleSnapshot, group_id: str) -> str:
	group = next((item for item in snapshot.groups if item["id"] == group_id), None)
	if group is None:
		raise KeyError("Группа не найдена")
	if group_id not in snapshot.schedules:
		raise ValueError("Для выбранной группы нет расписания")

	now = datetime.now(LOCAL_TIMEZONE)
	today = now.date()
	until = today + timedelta(days=90)
	local_timezone = LOCAL_TIMEZONE
	lines = [
		"BEGIN:VCALENDAR",
		"VERSION:2.0",
		"PRODID:-//TIUE Student Schedule//RU",
		"CALSCALE:GREGORIAN",
		"METHOD:PUBLISH",
		f"X-WR-CALNAME:{_ical_escape('Расписание ' + group['name'])}",
		"X-WR-TIMEZONE:Asia/Tashkent",
		"REFRESH-INTERVAL;VALUE=DURATION:PT6H",
		"X-PUBLISHED-TTL:PT6H",
	]
	uid_counts: dict[str, int] = {}

	for day_index, lessons in enumerate(snapshot.schedules[group_id]):
		weekday = _weekday_index(
			snapshot.days[day_index] if day_index < len(snapshot.days) else "",
			day_index,
		)
		if weekday < 0:
			continue
		first_date = today + timedelta(days=(weekday - today.weekday()) % 7)
		for lesson in lessons:
			start_value = lesson.get("start", "")
			end_value = lesson.get("end", "")
			if bool(start_value) != bool(end_value):
				raise ValueError(f"Для занятия «{lesson['subject']}» не указано начало или окончание")
			if not start_value:
				continue
			try:
				start_time = datetime.strptime(start_value, "%H:%M").time()
				end_time = datetime.strptime(end_value, "%H:%M").time()
			except ValueError as error:
				raise ValueError(f"Некорректное время у занятия «{lesson['subject']}»") from error

			event_date = first_date
			local_start = datetime.combine(event_date, start_time, local_timezone)
			if event_date == today and local_start <= now:
				event_date += timedelta(days=7)
				local_start += timedelta(days=7)
			if event_date > until:
				continue
			local_end = datetime.combine(event_date, end_time, local_timezone)
			if local_end <= local_start:
				local_end += timedelta(days=1)

			description_parts = [snapshot.timetable_name]
			if lesson.get("teacher"):
				description_parts.append(f"Преподаватель: {lesson['teacher']}")
			if lesson.get("group"):
				description_parts.append(f"Подгруппа: {lesson['group']}")
			if lesson.get("weeks"):
				description_parts.append(f"Недели по EduPage: {lesson['weeks']}")
			location = lesson.get("room", "")
			uid_source = ":".join((
				group_id,
				str(day_index),
				start_value,
				end_value,
				lesson["subject"],
				lesson.get("teacher", ""),
				lesson.get("group", ""),
			))
			occurrence = uid_counts.get(uid_source, 0)
			uid_counts[uid_source] = occurrence + 1
			uid = hashlib.sha256(f"{uid_source}:{occurrence}".encode("utf-8")).hexdigest()
			lines.extend([
				"BEGIN:VEVENT",
				f"UID:{uid}@tiue-schedule",
				f"DTSTAMP:{now.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}",
				f"DTSTART:{local_start.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}",
				f"DTEND:{local_end.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}",
				"RRULE:FREQ=WEEKLY;UNTIL="
				f"{datetime.combine(until, datetime.max.time(), local_timezone).astimezone(timezone.utc):%Y%m%dT%H%M%SZ}",
				f"SUMMARY:{_ical_escape(lesson['subject'])}",
				f"DESCRIPTION:{_ical_escape(chr(10).join(description_parts))}",
			])
			if location:
				lines.append(f"LOCATION:{_ical_escape(location)}")
			lines.append("END:VEVENT")
	lines.append("END:VCALENDAR")
	return "\r\n".join(
		folded_line
		for line in lines
		for folded_line in _ical_fold(line)
	) + "\r\n"


class ScheduleDatabase:
	def __init__(self, path: str, users_path: str | None = None) -> None:
		self.path = path
		if users_path:
			self.users_path = Path(users_path).expanduser()
		elif path == ":memory:":
			self.users_path = None
		else:
			self.users_path = Path(path).expanduser().with_name("users.json")
		self.users_file_lock = threading.Lock()
		if path != ":memory:":
			Path(path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
		if self.users_path is not None:
			self.users_path.parent.mkdir(parents=True, exist_ok=True)

	def initialize(self) -> None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			connection.executescript(
				"""
				CREATE TABLE IF NOT EXISTS subscribers (
					chat_id INTEGER PRIMARY KEY,
					group_id TEXT,
					notifications_enabled INTEGER NOT NULL DEFAULT 1,
					username TEXT,
					first_name TEXT,
					last_name TEXT,
					group_name TEXT,
					group_selected_at TEXT,
					last_seen_at TEXT
				);
				CREATE TABLE IF NOT EXISTS snapshots (
					group_id TEXT PRIMARY KEY,
					signature TEXT NOT NULL,
					timetable_id TEXT NOT NULL,
					timetable_name TEXT NOT NULL
				);
				CREATE TABLE IF NOT EXISTS bot_state (
					key TEXT PRIMARY KEY,
					value TEXT NOT NULL
				);
				CREATE TABLE IF NOT EXISTS group_selection_tokens (
					token_hash TEXT PRIMARY KEY,
					chat_id INTEGER NOT NULL,
					expires_at REAL NOT NULL
				);
				CREATE TABLE IF NOT EXISTS administrators (
					chat_id INTEGER PRIMARY KEY,
					created_at TEXT NOT NULL
				);
				CREATE TABLE IF NOT EXISTS admin_login_attempts (
					chat_id INTEGER PRIMARY KEY,
					failed_attempts INTEGER NOT NULL DEFAULT 0,
					pending_until REAL NOT NULL DEFAULT 0,
					locked_until REAL NOT NULL DEFAULT 0
				);
				CREATE TABLE IF NOT EXISTS admin_sessions (
					token_hash TEXT PRIMARY KEY,
					chat_id INTEGER NOT NULL,
					expires_at REAL NOT NULL
				);
				CREATE TABLE IF NOT EXISTS feedback (
					id INTEGER PRIMARY KEY AUTOINCREMENT,
					category TEXT NOT NULL CHECK (category IN ('suggestion', 'bug')),
					message TEXT NOT NULL,
					created_at TEXT NOT NULL,
					is_read INTEGER NOT NULL DEFAULT 0
				);
				"""
			)
			try:
				connection.execute("PRAGMA journal_mode=WAL")
			except sqlite3.OperationalError:
				LOG.warning("Could not enable WAL mode for %s", self.path)
			connection.execute("BEGIN IMMEDIATE")
			columns = {
				row[1]: row
				for row in connection.execute("PRAGMA table_info(subscribers)")
			}
			if columns["group_id"][3]:
				connection.execute("DROP TABLE IF EXISTS subscribers_migrated")
				connection.execute(
					"""
					CREATE TABLE subscribers_migrated (
						chat_id INTEGER PRIMARY KEY,
						group_id TEXT,
						notifications_enabled INTEGER NOT NULL DEFAULT 1,
						username TEXT,
						first_name TEXT,
						last_name TEXT,
						group_name TEXT,
						group_selected_at TEXT,
						last_seen_at TEXT
					)
					"""
				)
				preserved_columns = [
					name for name in (
						"chat_id",
						"group_id",
						"notifications_enabled",
						"username",
						"first_name",
						"last_name",
						"group_name",
						"group_selected_at",
						"last_seen_at",
					)
					if name in columns
				]
				column_list = ", ".join(preserved_columns)
				connection.execute(
					f"INSERT INTO subscribers_migrated ({column_list}) "
					f"SELECT {column_list} FROM subscribers"
				)
				connection.execute("DROP TABLE subscribers")
				connection.execute(
					"ALTER TABLE subscribers_migrated RENAME TO subscribers"
				)
				columns = {
					row[1]: row
					for row in connection.execute("PRAGMA table_info(subscribers)")
				}

			for name in (
				"username",
				"first_name",
				"last_name",
				"group_name",
				"group_selected_at",
				"last_seen_at",
			):
				if name not in columns:
					connection.execute(f"ALTER TABLE subscribers ADD COLUMN {name} TEXT")
			connection.commit()
		self._restore_users()
		self._save_users()

	def _read_users(self) -> list[dict[str, Any]] | None:
		if self.users_path is None or not self.users_path.exists():
			return None
		try:
			payload = json.loads(self.users_path.read_text(encoding="utf-8"))
		except (OSError, json.JSONDecodeError) as error:
			raise RuntimeError(f"Could not read user list from {self.users_path}") from error
		if not isinstance(payload, list):
			raise RuntimeError(f"User list in {self.users_path} must be a JSON array")

		users: dict[int, dict[str, Any]] = {}
		for user in payload:
			if (
				not isinstance(user, dict)
				or not isinstance(user.get("chat_id"), int)
				or isinstance(user.get("chat_id"), bool)
				or not isinstance(user.get("group_id"), str)
				or not user["group_id"]
				or (
					user.get("group_name") is not None
					and not isinstance(user.get("group_name"), str)
				)
				or (
					user.get("group_selected_at") is not None
					and not isinstance(user.get("group_selected_at"), str)
				)
			):
				raise RuntimeError(f"Invalid user entry in {self.users_path}")
			if user["chat_id"] in users:
				raise RuntimeError(f"Duplicate chat ID in {self.users_path}")
			users[user["chat_id"]] = user
		return [users[chat_id] for chat_id in sorted(users)]

	def _restore_users(self) -> None:
		users = self._read_users()
		if not users:
			return
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.executemany(
				"""
				INSERT INTO subscribers (chat_id, group_id, group_name, group_selected_at)
				VALUES (?, ?, ?, ?)
				ON CONFLICT(chat_id) DO UPDATE SET
					group_id = excluded.group_id,
					group_name = COALESCE(excluded.group_name, subscribers.group_name),
					group_selected_at = COALESCE(
						excluded.group_selected_at,
						subscribers.group_selected_at
					)
				""",
				[
					(
						user["chat_id"],
						user["group_id"],
						user.get("group_name"),
						user.get("group_selected_at"),
					)
					for user in users
				],
			)

	def _save_users(self) -> None:
		if self.users_path is None:
			return
		with self.users_file_lock:
			with closing(sqlite3.connect(self.path, timeout=30)) as connection:
				users = [
					{
						"chat_id": int(row[0]),
						"group_id": str(row[1]),
						"group_name": row[2],
						"group_selected_at": row[3],
					}
					for row in connection.execute(
						"""
						SELECT chat_id, group_id, group_name, group_selected_at
						FROM subscribers
						WHERE group_id IS NOT NULL
						ORDER BY chat_id
						"""
					)
				]
			temp_path: str | None = None
			try:
				with tempfile.NamedTemporaryFile(
					mode="w",
					encoding="utf-8",
					dir=self.users_path.parent,
					prefix=f".{self.users_path.name}.",
					suffix=".tmp",
					delete=False,
				) as temporary_file:
					temp_path = temporary_file.name
					json.dump(users, temporary_file, ensure_ascii=False, indent=2)
					temporary_file.write("\n")
					temporary_file.flush()
					os.fsync(temporary_file.fileno())
				os.replace(temp_path, self.users_path)
			finally:
				if temp_path is not None and os.path.exists(temp_path):
					os.unlink(temp_path)

	def save_snapshots(self, snapshot: ScheduleSnapshot) -> list[dict[str, str]]:
		changed: list[dict[str, str]] = []
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			for group in snapshot.groups:
				group_id = group["id"]
				signature = snapshot.signatures[group_id]
				old = connection.execute(
					"SELECT signature FROM snapshots WHERE group_id = ?",
					(group_id,),
				).fetchone()
				if old is not None and old[0] != signature:
					changed.append(group)
				connection.execute(
					"""
					INSERT INTO snapshots (group_id, signature, timetable_id, timetable_name)
					VALUES (?, ?, ?, ?)
					ON CONFLICT(group_id) DO UPDATE SET
						signature = excluded.signature,
						timetable_id = excluded.timetable_id,
						timetable_name = excluded.timetable_name
					""",
					(group_id, signature, snapshot.timetable_id, snapshot.timetable_name),
				)
		return changed

	def remember_user(
		self,
		chat_id: int,
		username: str | None,
		first_name: str | None,
		last_name: str | None,
	) -> None:
		last_seen_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"""
				INSERT INTO subscribers
					(chat_id, group_id, username, first_name, last_name, last_seen_at)
				VALUES (?, NULL, ?, ?, ?, ?)
				ON CONFLICT(chat_id) DO UPDATE SET
					username = COALESCE(excluded.username, subscribers.username),
					first_name = COALESCE(excluded.first_name, subscribers.first_name),
					last_name = COALESCE(excluded.last_name, subscribers.last_name),
					last_seen_at = excluded.last_seen_at
				""",
				(chat_id, username, first_name, last_name, last_seen_at),
			)

	def set_group(
		self,
		chat_id: int,
		group_id: str,
		group_name: str | None = None,
	) -> None:
		group_selected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"""
				INSERT INTO subscribers (chat_id, group_id, group_name, group_selected_at)
				VALUES (?, ?, ?, ?)
				ON CONFLICT(chat_id) DO UPDATE SET
					group_id = excluded.group_id,
					group_name = COALESCE(excluded.group_name, subscribers.group_name),
					group_selected_at = excluded.group_selected_at
				""",
				(chat_id, group_id, group_name, group_selected_at),
			)
		self._save_users()

	def create_group_selection_token(self, chat_id: int) -> str:
		token = secrets.token_urlsafe(32)
		token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"DELETE FROM group_selection_tokens WHERE expires_at <= ?",
				(time.time(),),
			)
			connection.execute(
				"""
				INSERT INTO group_selection_tokens (token_hash, chat_id, expires_at)
				VALUES (?, ?, ?)
				""",
				(token_hash, chat_id, time.time() + 900),
			)
		return token

	def complete_group_selection(
		self,
		token: str,
		group_id: str,
		group_name: str,
	) -> bool:
		token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
		now = time.time()
		group_selected_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			row = connection.execute(
				"""
				SELECT chat_id FROM group_selection_tokens
				WHERE token_hash = ? AND expires_at > ?
				""",
				(token_hash, now),
			).fetchone()
			if row is None:
				return False
			chat_id = int(row[0])
			connection.execute(
				"""
				INSERT INTO subscribers (chat_id, group_id, group_name, group_selected_at)
				VALUES (?, ?, ?, ?)
				ON CONFLICT(chat_id) DO UPDATE SET
					group_id = excluded.group_id,
					group_name = excluded.group_name,
					group_selected_at = excluded.group_selected_at
				""",
				(chat_id, group_id, group_name, group_selected_at),
			)
			connection.execute(
				"DELETE FROM group_selection_tokens WHERE token_hash = ?",
				(token_hash,),
			)
		self._save_users()
		return True

	def get_subscriber(self, chat_id: int) -> tuple[str, bool] | None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			row = connection.execute(
				"SELECT group_id, notifications_enabled FROM subscribers WHERE chat_id = ?",
				(chat_id,),
			).fetchone()
		return (str(row[0]), bool(row[1])) if row and row[0] is not None else None

	def start_admin_login(self, chat_id: int) -> bool:
		now = time.time()
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			row = connection.execute(
				"SELECT locked_until FROM admin_login_attempts WHERE chat_id = ?",
				(chat_id,),
			).fetchone()
			if row is not None and float(row[0]) > now:
				return False
			connection.execute(
				"""
				INSERT INTO admin_login_attempts (chat_id, failed_attempts, pending_until, locked_until)
				VALUES (?, 0, ?, 0)
				ON CONFLICT(chat_id) DO UPDATE SET pending_until = excluded.pending_until
				""",
				(chat_id, now + 300),
			)
		return True

	def admin_login_pending(self, chat_id: int) -> bool:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			row = connection.execute(
				"SELECT pending_until FROM admin_login_attempts WHERE chat_id = ?",
				(chat_id,),
			).fetchone()
		return row is not None and float(row[0]) > time.time()

	def cancel_admin_login(self, chat_id: int) -> None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"UPDATE admin_login_attempts SET pending_until = 0 WHERE chat_id = ?",
				(chat_id,),
			)

	def verify_admin_password(self, chat_id: int, password: str, expected_password: str) -> str:
		now = time.time()
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			row = connection.execute(
				"""
				SELECT failed_attempts, pending_until, locked_until
				FROM admin_login_attempts WHERE chat_id = ?
				""",
				(chat_id,),
			).fetchone()
			if row is None or float(row[1]) <= now:
				return "expired"
			if float(row[2]) > now:
				return "locked"
			if expected_password and hmac.compare_digest(
				password.encode("utf-8"),
				expected_password.encode("utf-8"),
			):
				connection.execute(
					"INSERT OR IGNORE INTO administrators (chat_id, created_at) VALUES (?, ?)",
					(chat_id, datetime.now(timezone.utc).isoformat(timespec="seconds")),
				)
				connection.execute(
					"DELETE FROM admin_login_attempts WHERE chat_id = ?",
					(chat_id,),
				)
				return "success"
			failed_attempts = int(row[0]) + 1
			locked_until = now + 900 if failed_attempts >= 5 else 0
			connection.execute(
				"""
				UPDATE admin_login_attempts
				SET failed_attempts = ?, pending_until = ?, locked_until = ?
				WHERE chat_id = ?
				""",
				(failed_attempts, 0 if locked_until else float(row[1]), locked_until, chat_id),
			)
			return "locked" if locked_until else "invalid"

	def is_admin(self, chat_id: int) -> bool:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			return connection.execute(
				"SELECT 1 FROM administrators WHERE chat_id = ?",
				(chat_id,),
			).fetchone() is not None

	def administrators(self) -> list[int]:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			rows = connection.execute(
				"SELECT chat_id FROM administrators ORDER BY created_at"
			).fetchall()
		return [int(row[0]) for row in rows]

	def create_admin_session(self, chat_id: int) -> str | None:
		if not self.is_admin(chat_id):
			return None
		token = secrets.token_urlsafe(32)
		token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute("DELETE FROM admin_sessions WHERE expires_at <= ?", (time.time(),))
			connection.execute(
				"INSERT INTO admin_sessions (token_hash, chat_id, expires_at) VALUES (?, ?, ?)",
				(token_hash, chat_id, time.time() + 1800),
			)
		return token

	def admin_session_chat_id(self, token: str) -> int | None:
		if not token:
			return None
		token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			row = connection.execute(
				"""
				SELECT administrators.chat_id
				FROM admin_sessions
				JOIN administrators USING (chat_id)
				WHERE token_hash = ? AND expires_at > ?
				""",
				(token_hash, time.time()),
			).fetchone()
		return int(row[0]) if row else None

	def add_feedback(self, category: str, message: str) -> int:
		created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			cursor = connection.execute(
				"INSERT INTO feedback (category, message, created_at) VALUES (?, ?, ?)",
				(category, message, created_at),
			)
			return int(cursor.lastrowid)

	def list_feedback(self) -> list[dict[str, object]]:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			rows = connection.execute(
				"""
				SELECT id, category, message, created_at, is_read
				FROM feedback ORDER BY id DESC LIMIT 500
				"""
			).fetchall()
		return [
			{
				"id": int(row[0]),
				"category": str(row[1]),
				"message": str(row[2]),
				"created_at": str(row[3]),
				"is_read": bool(row[4]),
			}
			for row in rows
		]

	def unread_feedback_count(self) -> int:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			row = connection.execute(
				"SELECT COUNT(*) FROM feedback WHERE is_read = 0"
			).fetchone()
		return int(row[0])

	def mark_feedback_read(self, feedback_ids: list[int]) -> None:
		if not feedback_ids:
			return
		placeholders = ",".join("?" for _ in feedback_ids)
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				f"UPDATE feedback SET is_read = 1 WHERE id IN ({placeholders}) AND is_read = 0",
				feedback_ids,
			)

	def toggle_notifications(self, chat_id: int) -> bool | None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			row = connection.execute(
				"SELECT notifications_enabled FROM subscribers WHERE chat_id = ?",
				(chat_id,),
			).fetchone()
			if row is None:
				return None
			enabled = not bool(row[0])
			connection.execute(
				"UPDATE subscribers SET notifications_enabled = ? WHERE chat_id = ?",
				(int(enabled), chat_id),
			)
		return enabled

	def set_notifications(self, chat_id: int, enabled: bool) -> None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"UPDATE subscribers SET notifications_enabled = ? WHERE chat_id = ?",
				(int(enabled), chat_id),
			)

	def subscribers_for_group(self, group_id: str) -> list[int]:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			rows = connection.execute(
				"SELECT chat_id FROM subscribers WHERE group_id = ? AND notifications_enabled = 1",
				(group_id,),
			).fetchall()
		return [int(row[0]) for row in rows]

	def get_update_offset(self) -> int:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection:
			row = connection.execute(
				"SELECT value FROM bot_state WHERE key = 'update_offset'"
			).fetchone()
		return int(row[0]) if row else 0

	def set_update_offset(self, offset: int) -> None:
		with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
			connection.execute(
				"""
				INSERT INTO bot_state (key, value) VALUES ('update_offset', ?)
				ON CONFLICT(key) DO UPDATE SET value = excluded.value
				""",
				(str(offset),),
			)


INDEX_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f4f6fb">
  <meta name="description" content="Актуальное расписание занятий TIUE по учебным группам.">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <meta name="apple-mobile-web-app-title" content="TIUE">
  <meta name="apple-mobile-web-app-status-bar-style" content="default">
  <link rel="manifest" href="/manifest.webmanifest">
  <link rel="icon" href="/icons/icon.svg" type="image/svg+xml">
  <link rel="apple-touch-icon" href="/icons/icon-192.png">
  <title>Расписание TIUE</title>
  <style>
    :root { color-scheme:light; font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; background:#f4f6fb; color:#172033; font-synthesis:none; text-rendering:optimizeLegibility; }
    * { box-sizing:border-box; }
    body { margin:0; min-height:100vh; background:radial-gradient(ellipse at 80% 0%,#e2eaff 0,transparent 34rem),#f4f6fb; }
    header { position:relative; overflow:hidden; color:#fff; padding:22px max(22px,calc((100vw - 1040px)/2)); background:linear-gradient(115deg,#14264c 0%,#273f75 58%,#375493 100%); }
    header::after { content:""; position:absolute; width:280px; height:280px; right:max(6%,calc((100vw - 1120px)/2)); top:-180px; border:1px solid #ffffff25; border-radius:50%; box-shadow:0 0 0 35px #ffffff0b,0 0 0 70px #ffffff08; pointer-events:none; }
    .brand { display:flex; align-items:center; gap:11px; position:relative; z-index:1; }
    .header-top { display:flex; align-items:center; justify-content:space-between; gap:16px; position:relative; z-index:2; }
    .header-actions { display:flex; align-items:center; gap:9px; }
    .menu-button { display:grid; place-items:center; width:42px; height:42px; border:1px solid #ffffff38; border-radius:12px; color:#fff; background:#ffffff12; font-family:inherit; font-size:20px; cursor:pointer; transition:background .16s ease,border-color .16s ease; }
    .menu-button:hover { border-color:#ffffff70; background:#ffffff20; }
    .menu-button:focus-visible,.menu-close:focus-visible,.menu-action:focus-visible,.dialog-close:focus-visible { outline:2px solid #536fb0; outline-offset:3px; }
    .contact-link { display:inline-flex; align-items:center; gap:8px; padding:10px 14px; border:1px solid #ffffff38; border-radius:12px; color:#fff; background:#ffffff12; font-size:12px; font-weight:700; text-decoration:none; transition:background .16s ease,border-color .16s ease,transform .16s ease; }
    .contact-link:hover { transform:translateY(-1px); border-color:#ffffff70; background:#ffffff20; }
    .contact-link:focus-visible { outline:2px solid #fff; outline-offset:3px; }
    .contact-icon { display:grid; place-items:center; width:20px; height:20px; border-radius:7px; color:#fff; background:#ffffff20; font-size:13px; }
    .install-button { display:none; }
    .menu-dialog { position:fixed; inset:68px 12px auto auto; width:min(320px,calc(100vw - 24px)); max-width:none; max-height:calc(100dvh - 84px); margin:0; padding:0; overflow:auto; border:0; border-radius:18px; color:#172033; background:transparent; }
    .menu-dialog[open] { animation:menu-slide-in .18s ease-out; }
    .menu-dialog::backdrop { background:#101a2e80; }
    .menu-panel { display:flex; flex-direction:column; gap:10px; padding:18px; border-radius:18px; background:#fff; box-shadow:0 16px 44px #101a2e24; }
    .menu-heading { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:2px; }
    .menu-heading h2 { margin:0; color:#1b2942; font-size:20px; }
    .menu-close,.dialog-close { display:grid; place-items:center; width:38px; height:38px; border:1px solid #e1e6ef; border-radius:11px; color:#53627a; background:#fff; font:inherit; font-size:20px; cursor:pointer; }
    .menu-action { display:flex; align-items:center; min-height:48px; padding:12px 14px; border:1px solid #e4e9f2; border-radius:12px; color:#253653; background:#fff; font:inherit; font-size:14px; font-weight:650; text-align:left; text-decoration:none; cursor:pointer; }
    .menu-action:hover { border-color:#b8c8e8; background:#f7f9ff; }
    .menu-note { margin:5px 2px 0; color:#758198; font-size:12px; line-height:1.55; }
    .install-help { width:min(440px,calc(100vw - 32px)); max-height:calc(100dvh - 32px); overflow:auto; padding:24px; border:0; border-radius:18px; color:#263550; box-shadow:0 24px 70px #101a2e35; }
    .install-help::backdrop { background:#101a2e80; }
    .install-help h2 { margin:0 42px 10px 0; color:#1b2942; font-size:21px; }
    .install-help p,.install-help li { color:#65728a; font-size:14px; line-height:1.6; }
    .install-help ol { padding-left:22px; }
    #install-address { width:100%; padding:10px; border:1px solid #dce3ef; border-radius:10px; color:#263550; background:#f7f9ff; font:inherit; font-size:13px; }
    .dialog-close { position:absolute; top:16px; right:16px; }
    @keyframes menu-slide-in { from { transform:translateY(-8px); opacity:.7; } to { transform:translateY(0); opacity:1; } }
    .brand-mark { display:grid; place-items:center; width:38px; height:38px; border:1px solid #ffffff38; border-radius:12px; background:#ffffff16; font-size:17px; font-weight:800; letter-spacing:-1px; }
    .brand-name { font-size:14px; font-weight:750; letter-spacing:.08em; }
    .hero { position:relative; z-index:1; max-width:650px; padding:32px 0 25px; }
    .eyebrow { margin:0 0 9px; color:#b9cdf9; font-size:11px; font-weight:750; letter-spacing:.16em; text-transform:uppercase; }
    header h1 { margin:0 0 9px; font-size:clamp(29px,5vw,43px); line-height:1.08; letter-spacing:-.045em; }
    header p { margin:0; color:#d0dbf1; font-size:15px; }
    main { width:min(100% - 36px,960px); margin:26px auto 0; padding:0 0 36px; }
    .toolbar { display:flex; flex-wrap:wrap; align-items:center; gap:18px; padding:17px 20px; border:1px solid #e4e9f2; border-radius:18px; background:#fff; box-shadow:0 12px 34px #2038620d; }
    .toolbar-icon { display:grid; flex:0 0 44px; place-items:center; width:44px; height:44px; border-radius:14px; color:#38589b; background:#edf2ff; font-size:20px; }
    label { display:grid; flex:1; min-width:0; gap:6px; color:#6b7890; font-size:12px; font-weight:700; letter-spacing:.02em; }
    select { width:100%; min-height:27px; padding:2px 28px 2px 0; border:0; outline:0; color:#1b2942; background:transparent; font-family:inherit; font-size:17px; font-weight:700; cursor:pointer; }
    select:focus-visible { outline:2px solid #5b78c4; outline-offset:4px; border-radius:5px; }
    .calendar-link { display:inline-flex; flex:0 0 auto; align-items:center; justify-content:center; min-height:42px; padding:10px 14px; border:1px solid #dce5f5; border-radius:12px; color:#304f91; background:#f7f9ff; font-size:12px; font-weight:700; text-decoration:none; }
    .calendar-link:hover { border-color:#b8c8e8; background:#edf2ff; }
    .calendar-link:focus-visible { outline:2px solid #5b78c4; outline-offset:3px; }
    #connection-status { margin:12px 2px 0; padding:10px 12px; border:1px solid #f0dfb8; border-radius:10px; color:#765516; background:#fff9e9; font-size:12px; line-height:1.5; }
    #version { display:inline-flex; align-items:center; gap:8px; margin:14px 2px 8px; color:#8a94a6; font-size:11px; font-weight:550; }
    #version::before { content:""; width:6px; height:6px; border-radius:50%; background:#49ad87; box-shadow:0 0 0 3px #49ad871c; }
    nav { display:flex; align-items:center; gap:7px; overflow-x:auto; padding:2px 2px 12px; scrollbar-width:thin; }
    nav button { flex:0 0 auto; min-width:64px; border:1px solid #e1e6ef; background:#fff; color:#68758c; border-radius:12px; padding:10px 16px; cursor:pointer; font-family:inherit; font-size:13px; font-weight:650; transition:transform .16s ease,border-color .16s ease,background .16s ease,box-shadow .16s ease; }
    nav button:hover { transform:translateY(-1px); border-color:#b8c8e8; }
    nav button.active { color:white; border-color:#314f91; background:linear-gradient(135deg,#294477,#3c5fa7); box-shadow:0 5px 13px #304e8c35; }
    .student-tools { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(260px,1fr); gap:13px; margin-top:17px; }
    .next-class { min-height:104px; padding:16px 19px; border:1px solid #dce5f5; border-radius:16px; background:linear-gradient(120deg,#fff,#f4f7ff); box-shadow:0 8px 22px #20386209; }
    .tool-eyebrow { margin:0 0 7px; color:#6680b5; font-size:10px; font-weight:800; letter-spacing:.12em; text-transform:uppercase; }
    .next-title { margin:0; color:#1c2940; font-size:16px; font-weight:750; line-height:1.4; }
    .next-detail { margin:5px 0 0; color:#758198; font-size:12px; }
    .search-box { display:flex; align-items:center; gap:9px; min-width:0; padding:0 14px; border:1px solid #e4e9f2; border-radius:15px; background:white; box-shadow:0 8px 22px #20386209; }
    .search-box span { color:#7183a7; font-size:17px; }
    #schedule-search { width:100%; min-width:0; padding:14px 0; border:0; outline:0; color:#1d2a42; background:transparent; font-family:inherit; font-size:13px; font-weight:500; }
    #schedule-search:focus-visible { outline:2px solid #5b78c4; outline-offset:3px; border-radius:5px; }
    .today-button { flex:0 0 auto; min-width:0; min-height:32px; padding:6px 10px; border:1px solid transparent; border-radius:10px; color:#62728e; background:#edf2fb; font-family:inherit; font-size:11px; font-weight:650; cursor:pointer; }
    .today-button:hover { border-color:#d5deef; color:#304f91; background:#e6edfa; }
    .today-button.active { border-color:#314f91; color:#fff; background:#314f91; }
    #lessons { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr)); gap:13px; }
    .lesson { position:relative; overflow:hidden; min-width:0; padding:19px 20px 18px 23px; border:1px solid #e4e9f2; border-radius:16px; background:#fff; box-shadow:0 8px 22px #20386209; transition:transform .18s ease,box-shadow .18s ease; }
    .lesson:hover { transform:translateY(-2px); box-shadow:0 13px 26px #20386212; }
    .lesson::before { content:""; position:absolute; inset:0 auto 0 0; width:4px; background:linear-gradient(180deg,#6687d0,#3b5b9f); }
    .lesson-head { display:flex; justify-content:space-between; gap:14px; align-items:flex-start; }
    .lesson h2 { margin:0 0 12px; color:#1c2940; font-size:16px; line-height:1.45; letter-spacing:-.015em; }
    .period { flex:0 0 auto; padding:6px 9px; border:1px solid #e3eaff; border-radius:9px; color:#375590; background:#f3f6ff; font-size:11px; font-weight:750; white-space:nowrap; }
    .detail { display:flex; gap:7px; margin-top:7px; color:#758198; font-size:12px; line-height:1.45; }
    .detail:first-letter { color:#536b9e; }
    .empty,.error { grid-column:1/-1; margin:0; padding:32px 22px; border:1px dashed #d9e0ec; border-radius:16px; background:#fff; color:#758198; text-align:center; }
    .error { border-color:#f1d7d9; color:#a72b34; }
    .lesson-day { margin:-3px 0 9px; color:#7183a7; font-size:10px; font-weight:750; letter-spacing:.07em; text-transform:uppercase; }
    footer { margin-top:28px; color:#9099aa; text-align:center; font-size:12px; }
    footer a { color:#526da8; font-weight:650; text-decoration:none; }
    footer a:hover { text-decoration:underline; }
    @media(max-width:700px) { .student-tools { grid-template-columns:1fr; } }
    @media(max-width:600px) { header { padding:15px 16px 0; } .header-top { gap:8px; } .brand { gap:8px; } .brand-mark { width:34px; height:34px; } .brand-name { font-size:11px; } .header-actions { gap:6px; } .menu-button { width:38px; height:38px; } .contact-link { justify-content:center; gap:6px; padding:8px 9px; font-size:10px; } .contact-icon { width:18px; height:18px; font-size:11px; } .hero { padding:27px 0 23px; } main { width:min(100% - 28px,960px); margin-top:17px; } .toolbar { gap:13px; padding:14px; border-radius:15px; } .toolbar-icon { width:40px; height:40px; flex-basis:40px; } .calendar-link { flex:1 0 100%; } nav { margin-right:-14px; padding-right:14px; } #lessons { grid-template-columns:1fr; } .lesson { padding:16px 15px 16px 19px; } .lesson-head { gap:8px; } .period { font-size:10px; } .next-class { min-height:0; } .menu-panel { padding:20px 16px; } }
    @media(max-width:360px) { .brand-name { max-width:75px; line-height:1.2; } .contact-link { font-size:9px; } .contact-link span:last-child { max-width:116px; } }
    @media(prefers-reduced-motion:reduce) { *,*::before,*::after { scroll-behavior:auto!important; transition:none!important; } }
  </style>
</head>
<body>
  <header>
    <div class="header-top">
      <div class="brand"><span class="brand-mark" aria-hidden="true">T</span><span class="brand-name">TIUE · STUDENT</span></div>
      <div class="header-actions">
        <a class="contact-link" href="https://t.me/morkva_aa" target="_blank" rel="noopener noreferrer">
          <span class="contact-icon" aria-hidden="true">↗</span>
          <span>Связаться с разработчиком</span>
        </a>
        <button class="menu-button" id="menu-open" type="button" aria-label="Открыть меню" aria-haspopup="dialog" aria-controls="site-menu">☰</button>
      </div>
    </div>
    <div class="hero">
      <p class="eyebrow">Ваш учебный день</p>
      <h1>Расписание занятий</h1>
      <p>Всё важное о занятиях вашей группы — в одном месте.</p>
    </div>
  </header>
  <main>
    <section class="toolbar">
      <span class="toolbar-icon" aria-hidden="true">▦</span>
      <label>Учебная группа
        <select id="group" aria-label="Выберите учебную группу"></select>
      </label>
      <a class="calendar-link" id="calendar-link" href="/api/calendar">Добавить в календарь (.ics)</a>
    </section>
    <section class="student-tools" aria-label="Быстрый доступ к расписанию">
      <article class="next-class" aria-live="polite">
        <p class="tool-eyebrow">Следующая пара</p>
        <p class="next-title" id="next-title">Загружаем расписание…</p>
        <p class="next-detail" id="next-detail"></p>
      </article>
      <label class="search-box" for="schedule-search">
        <span aria-hidden="true">⌕</span>
        <input id="schedule-search" type="search" placeholder="Предмет, преподаватель или аудитория" autocomplete="off">
      </label>
    </section>
    <p id="connection-status" role="status" aria-live="polite" hidden></p>
    <p id="version" aria-live="polite">Загрузка расписания…</p>
    <nav id="days" aria-label="Дни недели">
      <button class="today-button" id="today-button" type="button" aria-pressed="false">Сегодня</button>
    </nav>
    <section id="lessons" aria-live="polite"></section>
    <footer>Источник расписания: <a href="https://tiue.edupage.org/timetable/" target="_blank" rel="noopener">TIUE EduPage</a></footer>
  </main>
  <dialog class="menu-dialog" id="site-menu" aria-labelledby="menu-title">
    <div class="menu-panel">
      <div class="menu-heading">
        <h2 id="menu-title">Меню</h2>
        <button class="menu-close" id="menu-close" type="button" aria-label="Закрыть меню">×</button>
      </div>
      <button class="menu-action install-button" id="install-app" type="button">Установить на экран</button>
      <a class="menu-action" href="/feedback?category=suggestion">Предложить улучшение</a>
      <a class="menu-action" href="/feedback?category=bug">Сообщить об ошибке</a>
      <p class="menu-note">Иконку нужно добавить один раз. После установки расписание будет открываться с экрана «Домой».</p>
    </div>
  </dialog>
  <dialog class="install-help" id="install-help" aria-labelledby="install-help-title">
    <button class="dialog-close" id="install-help-close" type="button" aria-label="Закрыть инструкцию">×</button>
    <h2 id="install-help-title">Установить расписание</h2>
    <p id="install-telegram-ios-help" hidden>Сейчас расписание открыто внутри Telegram. В меню браузера Telegram выберите «Открыть в Safari». Если такого пункта нет, скопируйте адрес сайта ниже и вставьте его в Safari.</p>
    <p id="install-telegram-android-help" hidden>Сейчас расписание открыто внутри Telegram. В меню браузера Telegram выберите «Открыть в браузере» или «Открыть в Chrome». Если такого пункта нет, скопируйте адрес сайта ниже и вставьте его в Chrome.</p>
    <p id="install-ios-help" hidden>На iPhone и iPad откройте страницу в Safari, нажмите «Поделиться» (квадрат со стрелкой вверх), затем «На экран Домой» → «Добавить».</p>
    <ol id="install-ios-steps" hidden>
      <li>Откройте эту страницу в Safari.</li>
      <li>Нажмите «Поделиться» (квадрат со стрелкой вверх).</li>
      <li>Выберите «На экран Домой», затем нажмите «Добавить».</li>
    </ol>
    <p id="install-android-help" hidden>В Chrome нажмите «Установить приложение», если появится системное окно. Если окна нет, откройте меню Chrome (⋮) и выберите «Установить приложение» или «Добавить на главный экран».</p>
    <p id="install-other-help" hidden>Откройте меню браузера и выберите «Установить приложение» или «Добавить на главный экран».</p>
    <button class="menu-action" id="copy-install-address" type="button">Скопировать адрес сайта</button>
    <input id="install-address" type="text" readonly aria-label="Адрес сайта расписания" hidden>
    <p id="install-copy-status" aria-live="polite"></p>
    <p>Это нужно сделать только один раз. Затем запускайте расписание нажатием на новую иконку.</p>
  </dialog>
  <script>
    const groupSelect = document.querySelector("#group");
    const daysNav = document.querySelector("#days");
    const lessonsSection = document.querySelector("#lessons");
    const versionLine = document.querySelector("#version");
    const searchInput = document.querySelector("#schedule-search");
    const todayButton = document.querySelector("#today-button");
    const nextTitle = document.querySelector("#next-title");
    const nextDetail = document.querySelector("#next-detail");
    const calendarLink = document.querySelector("#calendar-link");
    const connectionStatus = document.querySelector("#connection-status");
    let currentDay = new Date().getDay() === 0 ? 5 : new Date().getDay() - 1;
    let todayOnly = false;
    let currentSchedule;

    function weekdayIndex(dayName, fallback) {
      const name = dayName.toLocaleLowerCase("ru-RU");
      const prefixes = [
        ["понедель", "dushan", "monday", "mon"],
        ["вторник", "seshan", "tuesday", "tue"],
        ["сред", "chorshan", "wednesday", "wed"],
        ["четверг", "payshan", "thursday", "thu"],
        ["пятниц", "juma", "friday", "fri"],
        ["суббот", "shanba", "saturday", "sat"],
        ["воскрес", "yakshan", "sunday", "sun"]
      ];
      const matched = prefixes.findIndex((names) => names.some((prefix) => name.startsWith(prefix)));
      return matched >= 0 ? matched : fallback;
    }

    function tashkentNow() {
      const parts = new Intl.DateTimeFormat("en-GB", {
        timeZone: "Asia/Tashkent",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hourCycle: "h23"
      }).formatToParts(new Date());
      const values = Object.fromEntries(parts.map((part) => [part.type, part.value]));
      const date = new Date(Date.UTC(Number(values.year), Number(values.month) - 1, Number(values.day)));
      return {date, minutes: Number(values.hour) * 60 + Number(values.minute)};
    }

    function currentTashkentWeekday() {
      const now = tashkentNow();
      return now.date.getUTCDay() === 0 ? 6 : now.date.getUTCDay() - 1;
    }

    function dayNameIndex(weekday) {
      return currentSchedule.days.findIndex(
        (day, index) => weekdayIndex(day, index) === weekday
      );
    }

    function updateConnectionStatus(offlineSchedule = false) {
      if (offlineSchedule) {
        connectionStatus.textContent = `Нет подключения — показана сохранённая копия расписания. Данные EduPage обновлены: ${currentSchedule.updated_at}.`;
        connectionStatus.hidden = false;
      } else if (!navigator.onLine) {
        connectionStatus.textContent = currentSchedule
          ? `Нет подключения — показана сохранённая копия расписания. Данные EduPage обновлены: ${currentSchedule.updated_at}.`
          : "Нет подключения. Расписание пока не загружено.";
        connectionStatus.hidden = false;
      } else {
        connectionStatus.textContent = "";
        connectionStatus.hidden = true;
      }
    }

    function countdownText(totalMinutes) {
      if (totalMinutes < 60) return `через ${totalMinutes} мин`;
      const days = Math.floor(totalMinutes / 1440);
      const hours = Math.floor((totalMinutes % 1440) / 60);
      const minutes = totalMinutes % 60;
      if (days) return `через ${days} дн. ${hours} ч`;
      if (minutes) return `через ${hours} ч ${minutes} мин`;
      return `через ${hours} ч`;
    }

    function updateCalendarLink(groupId) {
      calendarLink.href = `/api/calendar?${new URLSearchParams({group_id: groupId})}`;
    }

    function updateNextClass() {
      if (!currentSchedule) return;
      const now = tashkentNow();
      const todayWeekday = now.date.getUTCDay() === 0 ? 6 : now.date.getUTCDay() - 1;
      const candidates = [];
      let inProgress = null;
      currentSchedule.days.forEach((day, dayIndex) => {
        const weekday = weekdayIndex(day, dayIndex);
        (currentSchedule.lessons[dayIndex] || []).forEach((lesson) => {
          if (!/^\\d{2}:\\d{2}$/.test(lesson.start) || !/^\\d{2}:\\d{2}$/.test(lesson.end)) return;
          const [hours, minutes] = lesson.start.split(":").map(Number);
          const [endHours, endMinutes] = lesson.end.split(":").map(Number);
          const startMinutes = hours * 60 + minutes;
          let endTotalMinutes = endHours * 60 + endMinutes;
          if (endTotalMinutes <= startMinutes) endTotalMinutes += 24 * 60;
          let daysUntil = (weekday - todayWeekday + 7) % 7;
          if (daysUntil === 0 && startMinutes <= now.minutes && endTotalMinutes > now.minutes) {
            inProgress = {lesson, endMinutes: endTotalMinutes % (24 * 60)};
            return;
          }
          if (daysUntil === 0 && startMinutes <= now.minutes) daysUntil = 7;
          candidates.push({lesson, day, daysUntil, minutes: startMinutes});
        });
      });
      if (inProgress) {
        nextTitle.textContent = `Сейчас идёт: ${inProgress.lesson.subject}`;
        nextDetail.textContent = `До ${String(Math.floor(inProgress.endMinutes / 60)).padStart(2, "0")}:${String(inProgress.endMinutes % 60).padStart(2, "0")}${inProgress.lesson.room ? ` · ${inProgress.lesson.room}` : ""}`;
        return;
      }
      candidates.sort((left, right) => left.daysUntil - right.daysUntil || left.minutes - right.minutes);
      if (!candidates.length) {
        nextTitle.textContent = "В расписании нет времени занятий";
        nextDetail.textContent = "";
        return;
      }
      const next = candidates[0];
      const dayLabel = next.daysUntil === 0 ? "Сегодня" : next.daysUntil === 1 ? "Завтра" : next.day;
      const minutesUntil = next.daysUntil * 1440 + next.minutes - now.minutes;
      nextTitle.textContent = next.lesson.subject;
      nextDetail.textContent = `${dayLabel} · ${next.lesson.start}${next.lesson.room ? ` · ${next.lesson.room}` : ""} · ${countdownText(minutesUntil)}`;
    }

    function showError(error) {
      lessonsSection.replaceChildren();
      const message = document.createElement("p");
      message.className = "error";
      message.textContent = `Не удалось загрузить расписание: ${error.message}`;
      lessonsSection.append(message);
    }

    function renderLessons() {
      daysNav.replaceChildren();
      daysNav.append(todayButton);
      currentSchedule.days.forEach((day, index) => {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = day;
        button.classList.toggle("active", !searchInput.value.trim() && !todayOnly && index === currentDay);
        button.hidden = todayOnly && currentDay >= 0 && index !== currentDay;
        button.addEventListener("click", () => { currentDay = index; todayOnly = false; renderLessons(); });
        daysNav.append(button);
      });
      todayButton.classList.toggle("active", todayOnly);
      todayButton.setAttribute("aria-pressed", String(todayOnly));

      lessonsSection.replaceChildren();
      const query = searchInput.value.trim().toLocaleLowerCase("ru-RU");
      const now = tashkentNow();
      const todayWeekday = now.date.getUTCDay() === 0 ? 6 : now.date.getUTCDay() - 1;
      const lessons = query
        ? currentSchedule.lessons.flatMap((dayLessons, dayIndex) => dayLessons
          .filter((lesson) => [lesson.subject, lesson.teacher, lesson.room, lesson.group]
            .some((value) => value.toLocaleLowerCase("ru-RU").includes(query)))
          .map((lesson) => {
            const weekday = weekdayIndex(currentSchedule.days[dayIndex], dayIndex);
            let daysUntil = (weekday - todayWeekday + 7) % 7;
            const startMinutes = /^\\d{2}:\\d{2}$/.test(lesson.start)
              ? Number(lesson.start.slice(0, 2)) * 60 + Number(lesson.start.slice(3))
              : 0;
            if (daysUntil === 0 && startMinutes <= now.minutes) daysUntil = 7;
            return {lesson, day: currentSchedule.days[dayIndex], daysUntil, startMinutes};
          }))
          .sort((left, right) => left.daysUntil - right.daysUntil || left.startMinutes - right.startMinutes)
        : todayOnly && currentDay < 0
          ? []
          : (currentSchedule.lessons[currentDay] || []).map((lesson) => ({lesson, day: ""}));
      if (!lessons.length) {
        const empty = document.createElement("p");
        empty.className = "empty";
        empty.textContent = query
          ? "По запросу ничего не найдено."
          : todayOnly
            ? "На сегодня занятий по расписанию нет."
            : "На этот день занятий нет.";
        lessonsSection.append(empty);
        return;
      }

      lessons.forEach(({lesson, day, daysUntil}) => {
        const card = document.createElement("article");
        card.className = "lesson";
        if (day) {
          const dayLabel = document.createElement("p");
          dayLabel.className = "lesson-day";
          const relativeDay = daysUntil === 0
            ? "Сегодня"
            : daysUntil === 1
              ? "Завтра"
              : daysUntil === 7
                ? `На следующей неделе · ${day}`
                : day;
          dayLabel.textContent = relativeDay;
          card.append(dayLabel);
        }
        const head = document.createElement("div");
        head.className = "lesson-head";
        const subject = document.createElement("h2");
        subject.textContent = lesson.subject;
        const period = document.createElement("span");
        period.className = "period";
        period.textContent = `${lesson.period} пара${lesson.start ? ` · ${lesson.start}–${lesson.end}` : ""}`;
        head.append(subject, period);
        card.append(head);
        [[lesson.teacher, "Преподаватель"], [lesson.room, "Аудитория"], [lesson.group, "Подгруппа"]]
          .filter(([value]) => value)
          .forEach(([value, label]) => {
            const detail = document.createElement("div");
            detail.className = "detail";
            detail.textContent = `${label}: ${value}`;
            card.append(detail);
          });
        lessonsSection.append(card);
      });
    }

    async function loadSchedule(groupId) {
      const response = await fetch(`/api/schedule?${new URLSearchParams({group_id: groupId})}`);
      if (!response.ok) throw new Error(await response.text());
      currentSchedule = await response.json();
      updateConnectionStatus(response.headers.get("X-TIUE-Offline") === "true");
      versionLine.textContent = `Обновлено ${currentSchedule.updated_at}`;
      versionLine.title = currentSchedule.timetable;
      const todayIndex = dayNameIndex(currentTashkentWeekday());
      currentDay = todayIndex >= 0 ? todayIndex : 0;
      todayOnly = false;
      renderLessons();
      updateNextClass();
    }

    async function start() {
      try {
        const response = await fetch("/api/groups");
        if (!response.ok) throw new Error(await response.text());
        const data = await response.json();
        data.groups.forEach((group) => {
          const option = document.createElement("option");
          option.value = group.id;
          option.textContent = group.name;
          groupSelect.append(option);
        });
        if (!data.groups.length) throw new Error("В расписании нет групп");
        const requested = new URLSearchParams(location.search).get("group_id");
        const saved = localStorage.getItem("tiue-group");
        const initial = data.groups.find((group) => group.id === requested)
          || data.groups.find((group) => group.id === saved)
          || data.groups[0];
        groupSelect.value = initial.id;
        updateCalendarLink(initial.id);
        localStorage.setItem("tiue-group", initial.id);
        await loadSchedule(initial.id);
        groupSelect.addEventListener("change", () => {
          updateCalendarLink(groupSelect.value);
          localStorage.setItem("tiue-group", groupSelect.value);
          loadSchedule(groupSelect.value).catch(showError);
        });
        searchInput.addEventListener("input", () => {
          if (searchInput.value.trim()) todayOnly = false;
          renderLessons();
        });
        todayButton.addEventListener("click", () => {
          const todayIndex = dayNameIndex(currentTashkentWeekday());
          todayOnly = true;
          currentDay = todayIndex;
          renderLessons();
        });
        setInterval(updateNextClass, 60000);
      } catch (error) {
        showError(error);
      }
    }

    window.addEventListener("offline", () => updateConnectionStatus());
    window.addEventListener("online", () => {
      connectionStatus.textContent = "Подключение восстановлено — обновляем расписание…";
      connectionStatus.hidden = false;
      if (groupSelect.value) loadSchedule(groupSelect.value).catch(showError);
    });

    start();
    let installPrompt;
    const installButton = document.querySelector("#install-app");
    const siteMenu = document.querySelector("#site-menu");
    const installHelp = document.querySelector("#install-help");
    const menuOpenButton = document.querySelector("#menu-open");
    const installAddress = document.querySelector("#install-address");
    const installCopyStatus = document.querySelector("#install-copy-status");
    installAddress.value = `${location.origin}/`;
    const userAgent = navigator.userAgent;
    const iosDevice = /iphone|ipad|ipod/i.test(userAgent)
      || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    const androidDevice = /android/i.test(userAgent);
    const openedFromTelegram = /Telegram/i.test(userAgent);
    const browserName = androidDevice ? "Chrome" : "Safari";
    document.querySelector("#install-telegram-ios-help").hidden = !openedFromTelegram || !iosDevice;
    document.querySelector("#install-telegram-android-help").hidden = !openedFromTelegram || !androidDevice;
    document.querySelector("#install-ios-help").hidden = openedFromTelegram || !iosDevice;
    document.querySelector("#install-ios-steps").hidden = openedFromTelegram || !iosDevice;
    document.querySelector("#install-android-help").hidden = openedFromTelegram || !androidDevice;
    document.querySelector("#install-other-help").hidden = iosDevice || androidDevice;
    if (androidDevice) {
      document.querySelector("#install-help-title").textContent = "Установить на Android";
      if (!window.matchMedia("(display-mode: standalone)").matches) {
        installButton.textContent = "Установить приложение";
        installButton.style.display = "flex";
      }
    }
    menuOpenButton.addEventListener("click", () => siteMenu.showModal());
    document.querySelector("#menu-close").addEventListener("click", () => siteMenu.close());
    document.querySelector("#install-help-close").addEventListener("click", () => installHelp.close());
    document.querySelector("#copy-install-address").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(installAddress.value);
        installCopyStatus.textContent = `Адрес скопирован. Откройте ${browserName} и вставьте его в адресную строку.`;
      } catch (error) {
        console.error("Could not copy the schedule URL", error);
        installAddress.hidden = false;
        installAddress.focus();
        installAddress.select();
        installCopyStatus.textContent = `Не удалось скопировать автоматически. Адрес выделен — скопируйте его и вставьте в ${browserName}.`;
      }
    });
    window.addEventListener("beforeinstallprompt", (event) => {
      event.preventDefault();
      installPrompt = event;
      installButton.style.display = "flex";
    });
    siteMenu.addEventListener("click", (event) => {
      if (event.target === siteMenu) siteMenu.close();
    });
    installHelp.addEventListener("click", (event) => {
      if (event.target === installHelp) installHelp.close();
    });
    installButton.addEventListener("click", async () => {
      if (!installPrompt) {
        siteMenu.close();
        installHelp.showModal();
        return;
      }
      try {
        await installPrompt.prompt();
        const choice = await installPrompt.userChoice;
        if (choice.outcome === "accepted") installButton.style.display = "none";
        installPrompt = null;
      } catch (error) {
        console.error("Could not open app installation prompt", error);
        siteMenu.close();
        installHelp.showModal();
      }
    });
    const standalone = window.matchMedia("(display-mode: standalone)").matches
      || navigator.standalone === true;
    if (iosDevice && !standalone) installButton.style.display = "flex";
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/service-worker.js").catch((error) => {
        console.error("Could not register offline support", error);
      });
    }
  </script>
</body>
</html>
"""

FEEDBACK_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f4f6fb">
  <title>Обратная связь — TIUE</title>
  <style>
    :root { color-scheme:light; font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; background:#f4f6fb; color:#172033; }
    * { box-sizing:border-box; }
    body { display:grid; min-height:100vh; place-items:center; margin:0; padding:20px; background:radial-gradient(ellipse at 15% 15%,#e1eaff 0,transparent 30rem),#f4f6fb; }
    main { width:min(100%,520px); padding:32px; border:1px solid #e4e9f2; border-radius:22px; background:white; box-shadow:0 24px 70px #243a6417; }
    .brand { margin-bottom:28px; color:#425d96; font-size:12px; font-weight:800; letter-spacing:.1em; }
    .eyebrow { margin:0 0 8px; color:#6480b7; font-size:10px; font-weight:800; letter-spacing:.15em; text-transform:uppercase; }
    h1 { margin:0 0 9px; color:#19263d; font-size:clamp(25px,7vw,32px); letter-spacing:-.04em; }
    .intro { margin:0; color:#748097; font-size:14px; line-height:1.6; }
    label { display:grid; gap:8px; margin-top:22px; color:#68758d; font-size:12px; font-weight:750; }
    select,textarea { width:100%; padding:13px; border:1px solid #dce3ef; border-radius:12px; outline:0; color:#1d2a42; background:#fff; font:inherit; font-size:14px; }
    textarea { min-height:160px; resize:vertical; line-height:1.5; }
    select:focus-visible,textarea:focus-visible { border-color:#6683c1; box-shadow:0 0 0 4px #6683c122; }
    button { width:100%; min-height:48px; margin-top:18px; border:0; border-radius:12px; color:#fff; background:linear-gradient(135deg,#294477,#3c5fa7); font:inherit; font-size:14px; font-weight:750; cursor:pointer; }
    button:disabled { opacity:.65; cursor:wait; }
    #status { min-height:22px; margin:12px 0 0; color:#748097; font-size:12px; line-height:1.5; }
    .error { color:#a72b34!important; }
    .back { display:inline-block; margin-top:19px; color:#526da8; font-size:13px; font-weight:650; text-decoration:none; }
    .back:hover { text-decoration:underline; }
    @media(max-width:520px) { main { padding:26px 21px; border-radius:19px; } }
  </style>
</head>
<body>
  <main>
    <div class="brand">TIUE · STUDENT</div>
    <p class="eyebrow">Помогите сделать сайт лучше</p>
    <h1>Обратная связь</h1>
    <p class="intro">Опишите идею или проблему — сообщение увидит администратор.</p>
    <form id="feedback-form">
      <label for="category">Тип обращения
        <select id="category" name="category">
          <option value="suggestion">Предложение по улучшению</option>
          <option value="bug">Сообщить об ошибке</option>
        </select>
      </label>
      <label for="message">Ваше сообщение
        <textarea id="message" name="message" maxlength="4000" required placeholder="Напишите подробнее (от 5 до 4000 символов)"></textarea>
      </label>
      <button type="submit">Отправить</button>
      <p id="status" aria-live="polite"></p>
    </form>
    <a class="back" href="/">← Вернуться к расписанию</a>
  </main>
  <script>
    const form = document.querySelector("#feedback-form");
    const category = document.querySelector("#category");
    const statusLine = document.querySelector("#status");
    const submitButton = form.querySelector("button");
    const requestedCategory = new URLSearchParams(location.search).get("category");
    if (["suggestion", "bug"].includes(requestedCategory)) category.value = requestedCategory;
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      submitButton.disabled = true;
      statusLine.className = "";
      statusLine.textContent = "Отправляем сообщение…";
      try {
        const response = await fetch("/api/feedback", {
          method: "POST",
          headers: {"Content-Type": "application/json"},
          body: JSON.stringify({category: category.value, message: form.elements.message.value})
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Не удалось отправить сообщение.");
        form.reset();
        category.value = ["suggestion", "bug"].includes(requestedCategory) ? requestedCategory : "suggestion";
        statusLine.textContent = "Спасибо! Сообщение отправлено администратору.";
      } catch (error) {
        statusLine.className = "error";
        statusLine.textContent = error.message;
      } finally {
        submitButton.disabled = false;
      }
    });
  </script>
</body>
</html>
"""

ADMIN_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f4f6fb">
  <title>Обращения — TIUE</title>
  <style>
    :root { color-scheme:light; font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; background:#f4f6fb; color:#172033; }
    * { box-sizing:border-box; }
    body { min-height:100vh; margin:0; background:radial-gradient(ellipse at 80% 0%,#e2eaff 0,transparent 34rem),#f4f6fb; }
    header { padding:24px max(20px,calc((100vw - 1000px)/2)); color:white; background:linear-gradient(115deg,#14264c,#375493); }
    header p { margin:0 0 7px; color:#b9cdf9; font-size:10px; font-weight:800; letter-spacing:.15em; text-transform:uppercase; }
    h1 { margin:0; font-size:clamp(25px,5vw,34px); letter-spacing:-.035em; }
    main { width:min(100% - 32px,960px); margin:25px auto; }
    #status { color:#718098; font-size:13px; }
    #items { display:grid; gap:12px; }
    article { padding:18px 20px; border:1px solid #e4e9f2; border-radius:16px; background:white; box-shadow:0 8px 22px #20386209; }
    .item-head { display:flex; justify-content:space-between; gap:12px; align-items:center; margin-bottom:11px; }
    .badge { padding:6px 9px; border-radius:8px; color:#375590; background:#f0f4ff; font-size:11px; font-weight:750; }
    time { color:#8791a3; font-size:11px; }
    article p { margin:0; color:#35425a; font-size:14px; line-height:1.65; white-space:pre-wrap; overflow-wrap:anywhere; }
    .empty { padding:28px; border:1px dashed #d9e0ec; border-radius:16px; color:#758198; background:white; text-align:center; }
    .error { color:#a72b34!important; }
    @media(max-width:520px) { header { padding:20px 18px; } main { margin-top:17px; } article { padding:15px; } }
  </style>
</head>
<body>
  <header><p>TIUE · Панель администратора</p><h1>Предложения и жалобы</h1></header>
  <main><p id="status" aria-live="polite">Загружаем обращения…</p><section id="items"></section></main>
  <script>
    const statusLine = document.querySelector("#status");
    const items = document.querySelector("#items");
    const adminToken = new URLSearchParams(location.hash.slice(1) || location.search).get("token") || "";
    history.replaceState(null, "", location.pathname);
    async function loadFeedback() {
      try {
        const response = await fetch("/api/admin/feedback", {
          headers: {Authorization: `Bearer ${adminToken}`}
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Нет доступа к панели.");
        items.replaceChildren();
        if (!result.feedback.length) {
          const empty = document.createElement("p");
          empty.className = "empty";
          empty.textContent = "Обращений пока нет.";
          items.append(empty);
        }
        result.feedback.forEach((entry) => {
          const card = document.createElement("article");
          const head = document.createElement("div");
          head.className = "item-head";
          const badge = document.createElement("span");
          badge.className = "badge";
          badge.textContent = entry.category === "bug" ? "Сообщение об ошибке" : "Предложение";
          const date = document.createElement("time");
          date.dateTime = entry.created_at;
          date.textContent = new Date(entry.created_at).toLocaleString("ru-RU");
          const message = document.createElement("p");
          message.textContent = entry.message;
          head.append(badge, date);
          card.append(head, message);
          items.append(card);
        });
        statusLine.textContent = `${result.feedback.length} обращений`;
      } catch (error) {
        statusLine.className = "error";
        statusLine.textContent = error.message;
      }
    }
    loadFeedback();
  </script>
</body>
</html>
"""

GROUP_SELECTION_HTML = """<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="theme-color" content="#f4f6fb">
  <meta name="description" content="Выберите учебную группу, чтобы посмотреть расписание TIUE.">
  <title>Выбор группы — расписание TIUE</title>
  <style>
    :root { color-scheme:light; font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif; background:#f4f6fb; color:#172033; font-synthesis:none; text-rendering:optimizeLegibility; }
    * { box-sizing:border-box; }
    body { position:relative; display:grid; min-height:100vh; place-items:center; overflow:hidden; margin:0; padding:22px; background:radial-gradient(ellipse at 15% 15%,#e1eaff 0,transparent 30rem),radial-gradient(ellipse at 100% 100%,#e9e5ff 0,transparent 28rem),#f4f6fb; }
    body::before,body::after { content:""; position:fixed; width:250px; height:250px; border:1px solid #d9e1f0; border-radius:50%; pointer-events:none; }
    body::before { top:-160px; right:-90px; box-shadow:0 0 0 28px #e6ebf5,0 0 0 56px #edf0f7; }
    body::after { bottom:-180px; left:-110px; box-shadow:0 0 0 30px #e8ebf5,0 0 0 60px #eef0f7; }
    main { position:relative; z-index:1; width:min(100%,480px); padding:34px; border:1px solid #e4e9f2; border-radius:22px; background:#ffffffed; box-shadow:0 24px 70px #243a6417; backdrop-filter:blur(14px); }
    .brand { display:flex; align-items:center; gap:10px; margin-bottom:32px; color:#425d96; font-size:12px; font-weight:800; letter-spacing:.1em; }
    .brand-mark { display:grid; width:36px; height:36px; place-items:center; border-radius:12px; color:white; background:linear-gradient(135deg,#294477,#5474ba); font-size:16px; letter-spacing:-1px; }
    .eyebrow { margin:0 0 9px; color:#6480b7; font-size:10px; font-weight:800; letter-spacing:.15em; text-transform:uppercase; }
    h1 { margin:0 0 10px; color:#19263d; font-size:clamp(25px,7vw,31px); letter-spacing:-.04em; line-height:1.15; }
    .intro { margin:0; color:#748097; font-size:14px; line-height:1.6; }
    label { display:grid; gap:9px; margin-top:27px; color:#68758d; font-size:12px; font-weight:750; }
    select { width:100%; min-height:52px; padding:0 14px; border:1px solid #dce3ef; border-radius:12px; outline:0; color:#1d2a42; background:#fff; font-family:inherit; font-size:14px; font-weight:600; }
    select:focus-visible { border-color:#6683c1; box-shadow:0 0 0 4px #6683c122; }
    select:disabled { color:#929bae; background:#f8f9fc; }
    #status { min-height:22px; margin:14px 0 0; color:#748097; font-size:12px; line-height:1.5; }
    .error { color:#a72b34!important; }
    @media(max-width:520px) { main { padding:27px 22px; border-radius:19px; } .brand { margin-bottom:27px; } }
  </style>
</head>
<body>
  <main>
    <div class="brand"><span class="brand-mark" aria-hidden="true">T</span><span>TIUE · STUDENT</span></div>
    <p class="eyebrow">Персональное расписание</p>
    <h1>Выберите учебную группу</h1>
    <p class="intro">Выберите свою группу — и мы сразу покажем актуальные занятия.</p>
    <label for="group">Учебная группа
      <select id="group" disabled>
        <option value="">Загрузка списка групп…</option>
      </select>
    </label>
    <p id="status" aria-live="polite"></p>
  </main>
  <script>
    const groupSelect = document.querySelector("#group");
    const statusLine = document.querySelector("#status");
    const selectionToken = new URLSearchParams(location.hash.slice(1) || location.search).get("token") || "";
    let submitting = false;

    function showError(message) {
      statusLine.className = "error";
      statusLine.textContent = message;
      groupSelect.disabled = false;
      submitting = false;
    }

    async function chooseGroup(groupId) {
      if (!groupId || submitting) return;
      submitting = true;
      groupSelect.disabled = true;
      statusLine.className = "";
      statusLine.textContent = "Открываем расписание…";
      try {
        if (selectionToken) {
          const response = await fetch("/api/group-selection", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({token: selectionToken, group_id: groupId})
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Не удалось сохранить выбор группы.");
        }
        localStorage.setItem("tiue-group", groupId);
        location.assign(`/?${new URLSearchParams({group_id: groupId})}`);
      } catch (error) {
        showError(error.message);
      }
    }

    groupSelect.addEventListener("change", () => chooseGroup(groupSelect.value));

    async function loadGroups() {
      try {
        const response = await fetch("/api/groups");
        if (!response.ok) throw new Error("Не удалось загрузить список групп.");
        const data = await response.json();
        if (!data.groups.length) throw new Error("В расписании пока нет групп.");
        groupSelect.replaceChildren(new Option("Выберите группу…", ""));
        data.groups.forEach((group) => groupSelect.add(new Option(group.name, group.id)));
        groupSelect.disabled = false;
      } catch (error) {
        showError(error.message);
      }
    }

    loadGroups();
  </script>
</body>
</html>
"""


class TelegramError(RuntimeError):
	def __init__(self, message: str, code: int | None = None, retry_after: int | None = None) -> None:
		super().__init__(message)
		self.code = code
		self.retry_after = retry_after


def telegram_request(token: str, method: str, payload: dict[str, object]) -> dict[str, Any]:
	body = json.dumps(payload).encode("utf-8")
	request = Request(
		f"https://api.telegram.org/bot{token}/{method}",
		data=body,
		headers={"Content-Type": "application/json"},
	)
	try:
		with urlopen(request, timeout=45 if method == "getUpdates" else 15) as response:
			result = json.loads(response.read().decode("utf-8"))
	except HTTPError as error:
		description = ""
		retry_after: int | None = None
		try:
			details = json.loads(error.read().decode("utf-8"))
			description = str(details.get("description", ""))
			value = (details.get("parameters") or {}).get("retry_after")
			retry_after = value if isinstance(value, int) else None
		except (OSError, ValueError, AttributeError):
			pass
		message = f"Telegram returned HTTP {error.code} for {method}"
		if description:
			message = f"{message}: {description}"
		raise TelegramError(message, error.code, retry_after) from error
	except URLError as error:
		raise RuntimeError(f"Could not reach Telegram for {method}: {error.reason}") from error
	except json.JSONDecodeError as error:
		raise RuntimeError(f"Telegram returned invalid JSON for {method}") from error
	if not isinstance(result, dict) or not result.get("ok"):
		description = result.get("description", "unknown Telegram API error") if isinstance(result, dict) else "invalid response"
		code = result.get("error_code") if isinstance(result, dict) else None
		raise TelegramError(
			f"Telegram {method} failed: {description}",
			code if isinstance(code, int) else None,
		)
	return result


def telegram_webhook_secret(token: str) -> str:
	configured = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
	if configured:
		if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", configured):
			raise ValueError("TELEGRAM_WEBHOOK_SECRET may only contain A-Z, a-z, 0-9, _ and - (max 256 characters)")
		return configured
	return hashlib.sha256(f"tiue-schedule-webhook:{token}".encode("utf-8")).hexdigest()


class ScheduleNotLoaded(RuntimeError):
	pass


class ScheduleService:
	def __init__(
		self,
		database: ScheduleDatabase,
		poll_interval: int,
		public_url: str = "",
	) -> None:
		self.database = database
		self.poll_interval = poll_interval
		self.public_url = public_url.rstrip("/")
		self.snapshot_lock = threading.Lock()
		self.snapshot: ScheduleSnapshot | None = None
		self.updated_at = ""

	def set_snapshot(self, snapshot: ScheduleSnapshot) -> None:
		with self.snapshot_lock:
			self.snapshot = snapshot
			self.updated_at = datetime.now(LOCAL_TIMEZONE).strftime("%d.%m.%Y %H:%M")

	def get_snapshot(self) -> tuple[ScheduleSnapshot, str]:
		with self.snapshot_lock:
			if self.snapshot is None:
				raise ScheduleNotLoaded("Schedule has not been loaded yet")
			return self.snapshot, self.updated_at

	def poll_for_changes(self) -> None:
		while True:
			# Retry quickly until the first successful load, then use the normal interval.
			time.sleep(self.poll_interval if self.snapshot is not None else min(self.poll_interval, 30))
			try:
				snapshot = fetch_current_schedule()
				changed = self.database.save_snapshots(snapshot)
				self.set_snapshot(snapshot)
				self.notify_changes(changed, snapshot)
				LOG.info("Checked EduPage timetable %s", snapshot.timetable_name)
			except (OSError, RuntimeError, ValueError, sqlite3.Error):
				LOG.exception("Could not check for timetable updates")

	def notify_changes(self, changed: list[dict[str, str]], snapshot: ScheduleSnapshot) -> None:
		for group in changed:
			self.notify_group(group, snapshot)

	def notify_group(self, group: dict[str, str], snapshot: ScheduleSnapshot) -> None:
		token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
		if not token:
			return
		text = (
			f"Опубликовано новое расписание для группы {group['name']}.\n"
			f"Версия: {snapshot.timetable_name}\n"
			"Откройте бота и нажмите «Расписание», чтобы посмотреть занятия."
		)
		for chat_id in self.database.subscribers_for_group(group["id"]):
			self._deliver_notification(token, chat_id, text, group["id"])
			time.sleep(0.05)  # stay far below Telegram's broadcast rate limit

	def _deliver_notification(self, token: str, chat_id: int, text: str, group_id: str) -> None:
		for attempt in range(2):
			try:
				telegram_request(token, "sendMessage", {
					"chat_id": chat_id,
					"text": text,
					"reply_markup": self.main_keyboard(chat_id, group_id),
				})
				return
			except TelegramError as error:
				if error.code == 403:
					LOG.info("Chat %s blocked the bot; notifications disabled", chat_id)
					self.database.set_notifications(chat_id, False)
					return
				if error.code == 429 and attempt == 0:
					time.sleep(min(error.retry_after or 1, 30))
					continue
				LOG.exception("Could not notify Telegram chat %s", chat_id)
				return
			except (OSError, RuntimeError, ValueError):
				LOG.exception("Could not notify Telegram chat %s", chat_id)
				return

	def admin_dashboard_url(self, chat_id: int) -> str:
		if not self.public_url:
			return ""
		session_token = self.database.create_admin_session(chat_id)
		if not session_token:
			return ""
		return f"{self.public_url}/admin#{urlencode({'token': session_token})}"

	def notify_feedback(self, feedback_id: int, category: str, message: str) -> bool:
		token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
		admins = self.database.administrators()
		if not token or not admins:
			LOG.warning(
				"Feedback %s was saved, but no Telegram administrator is available",
				feedback_id,
			)
			return False
		label = "Сообщение об ошибке" if category == "bug" else "Предложение по улучшению"
		text = f"Новое обращение #{feedback_id}: {label}\n\n{message[:3600]}"
		delivered = False
		for chat_id in admins:
			keyboard: dict[str, object] | None = None
			admin_url = self.admin_dashboard_url(chat_id)
			if admin_url:
				keyboard = {"inline_keyboard": [[{
					"text": "Открыть панель обращений",
					"url": admin_url,
				}]]}
			try:
				self.send_message(token, chat_id, text, keyboard)
				delivered = True
			except (OSError, RuntimeError, ValueError):
				LOG.exception("Could not notify administrator chat %s", chat_id)
		return delivered

	def submit_feedback(self, category: str, message: str) -> int:
		feedback_id = self.database.add_feedback(category, message)
		self.notify_feedback(feedback_id, category, message)
		return feedback_id

	def group_selection_url(self, chat_id: int) -> str:
		if not self.public_url:
			return ""
		selection_token = self.database.create_group_selection_token(chat_id)
		return f"{self.public_url}/groups#{urlencode({'token': selection_token})}"

	def main_keyboard(self, chat_id: int, group_id: str | None = None) -> dict[str, object]:
		schedule_url = self.public_url
		if schedule_url and group_id:
			schedule_url = f"{schedule_url}/?{urlencode({'group_id': group_id})}"
		buttons: list[list[dict[str, str]]] = []
		if schedule_url:
			buttons.append([{"text": "Расписание", "url": schedule_url}])
		selection_url = self.group_selection_url(chat_id)
		if selection_url:
			buttons.append([{"text": "Выбрать группу", "url": selection_url}])
		if self.public_url:
			buttons.append([{
				"text": "Открыть сайт",
				"url": self.public_url,
			}])
		return {"inline_keyboard": buttons}

	def day_keyboard(self, chat_id: int, group_id: str) -> dict[str, object]:
		snapshot, _ = self.get_snapshot()
		day_labels = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
		buttons = [
			{"text": day_labels[index] if index < len(day_labels) else day, "callback_data": f"day:{group_id}:{index}"}
			for index, day in enumerate(snapshot.days)
		]
		menu_buttons = [{"text": "Меню", "callback_data": "menu"}]
		selection_url = self.group_selection_url(chat_id)
		if selection_url:
			menu_buttons.insert(0, {"text": "Сменить группу", "url": selection_url})
		return {"inline_keyboard": [buttons, menu_buttons]}

	def send_message(self, token: str, chat_id: int, text: str, keyboard: dict[str, object] | None = None) -> None:
		payload: dict[str, object] = {"chat_id": chat_id, "text": text}
		if keyboard is not None:
			payload["reply_markup"] = keyboard
		telegram_request(token, "sendMessage", payload)

	def show_schedule(self, token: str, chat_id: int, group_id: str, day_index: int | None = None) -> None:
		snapshot, _ = self.get_snapshot()
		group = next((item for item in snapshot.groups if item["id"] == group_id), None)
		if group is None:
			self.send_message(
				token,
				chat_id,
				"Этой группы больше нет в расписании. Выберите её на сайте.",
				self.main_keyboard(chat_id),
			)
			return

		if day_index is None:
			day_index = datetime.now(LOCAL_TIMEZONE).weekday()
		if not 0 <= day_index < len(snapshot.days):
			day_index = 0
		lessons = snapshot.schedules[group_id][day_index]
		lines = [
			f"📚 {group['name']} — {snapshot.days[day_index]}",
			snapshot.timetable_name,
			"",
		]
		if not lessons:
			lines.append("На этот день занятий нет.")
		for lesson in lessons:
			time_range = f" · {lesson['start']}–{lesson['end']}" if lesson["start"] else ""
			lines.append(f"{lesson['period']} пара{time_range}: {lesson['subject']}")
			if lesson["teacher"]:
				lines.append(f"   Преподаватель: {lesson['teacher']}")
			if lesson["room"]:
				lines.append(f"   Аудитория: {lesson['room']}")
			if lesson["group"]:
				lines.append(f"   Подгруппа: {lesson['group']}")
		self.send_message(token, chat_id, "\n".join(lines), self.day_keyboard(chat_id, group_id))

	def handle_update(self, token: str, update: dict[str, Any]) -> None:
		message = update.get("message")
		if isinstance(message, dict):
			chat = message.get("chat")
			text = str(message.get("text") or "")
			if not isinstance(chat, dict) or not isinstance(chat.get("id"), int):
				return
			chat_id = chat["id"]
			user = message.get("from")
			if isinstance(user, dict):
				self.database.remember_user(
					chat_id,
					user.get("username") if isinstance(user.get("username"), str) else None,
					user.get("first_name") if isinstance(user.get("first_name"), str) else None,
					user.get("last_name") if isinstance(user.get("last_name"), str) else None,
				)
			command = text.split(maxsplit=1)[0].split("@", maxsplit=1)[0].lower() if text.startswith("/") else ""
			chat_type = chat.get("type")
			user_id = user.get("id") if isinstance(user, dict) else None
			private_owner = (
				chat_type == "private"
				and isinstance(user_id, int)
				and not isinstance(user_id, bool)
				and user_id == chat_id
			)

			if self.database.admin_login_pending(chat_id):
				if command == "/cancel":
					self.database.cancel_admin_login(chat_id)
					self.send_message(token, chat_id, "Вход в панель администратора отменён.")
					return
				result = self.database.verify_admin_password(
					chat_id,
					text,
					os.environ.get("ADMIN_PASSWORD", ""),
				)
				if result == "success":
					admin_url = self.admin_dashboard_url(chat_id)
					unread_count = self.database.unread_feedback_count()
					new_feedback_notice = (
						f"\n📩 Новых обращений: {unread_count}."
						if unread_count
						else ""
					)
					if admin_url:
						self.send_message(
							token,
							chat_id,
							"Пароль принят. Доступ администратора включён. "
							f"Ссылка на панель действует 30 минут.{new_feedback_notice}",
							{"inline_keyboard": [[{
								"text": "Открыть панель обращений",
								"url": admin_url,
							}]]},
						)
					else:
						self.send_message(
							token,
							chat_id,
							"Пароль принят, права администратора включены. "
							f"Для открытия панели настройте PUBLIC_URL.{new_feedback_notice}",
						)
				elif result == "locked":
					self.send_message(
						token,
						chat_id,
						"Слишком много неверных попыток. Попробуйте войти через 15 минут.",
					)
				elif result == "expired":
					self.send_message(
						token,
						chat_id,
						"Время ввода пароля истекло. Отправьте /admin, чтобы начать заново.",
					)
				else:
					self.send_message(
						token,
						chat_id,
						"Пароль неверный. Осталось ограниченное число попыток; для отмены отправьте /cancel.",
					)
				return

			if command == "/admin":
				if not private_owner:
					self.send_message(
						token,
						chat_id,
						"Вход администратора доступен только в личном чате с ботом.",
					)
					return
				if self.database.is_admin(chat_id):
					admin_url = self.admin_dashboard_url(chat_id)
					unread_count = self.database.unread_feedback_count()
					new_feedback_notice = (
						f" Новых обращений: {unread_count}."
						if unread_count
						else ""
					)
					if admin_url:
						self.send_message(
							token,
							chat_id,
							f"Панель администратора.{new_feedback_notice}",
							{"inline_keyboard": [[{
								"text": "Открыть панель обращений",
								"url": admin_url,
							}]]},
						)
					else:
						self.send_message(token, chat_id, "Для открытия панели настройте PUBLIC_URL.")
					return
				if not os.environ.get("ADMIN_PASSWORD"):
					LOG.error("ADMIN_PASSWORD is not configured; admin login is disabled")
					self.send_message(
						token,
						chat_id,
						"Вход администратора пока не настроен. Добавьте ADMIN_PASSWORD в переменные окружения.",
					)
					return
				if not self.database.start_admin_login(chat_id):
					self.send_message(
						token,
						chat_id,
						"Вход временно заблокирован после неверных попыток. Попробуйте позже.",
					)
					return
				self.send_message(
					token,
					chat_id,
					"Введите пароль администратора в течение 5 минут. Для отмены отправьте /cancel.",
				)
				return

			if command == "/start":
				self.database.set_notifications(chat_id, True)
				welcome = "👋 Привет! Я бот расписания TIUE. Помогу выбрать группу и посмотреть занятия."
				current = self.database.get_subscriber(chat_id)
				admin_notice = ""
				if self.database.is_admin(chat_id):
					unread_count = self.database.unread_feedback_count()
					if unread_count:
						admin_notice = f"\n\n📩 Новых обращений: {unread_count}."
				if current is None:
					self.send_message(
						token,
						chat_id,
						f"{welcome}\n\nНажмите «Выбрать группу» — выбор откроется на сайте.{admin_notice}",
						self.main_keyboard(chat_id),
					)
				else:
					self.send_message(
						token,
						chat_id,
						f"{welcome}\n\nВаша группа: {self.group_name(current[0])}. Откройте меню:{admin_notice}",
						self.main_keyboard(chat_id, current[0]),
					)
				if self.database.is_admin(chat_id) and admin_notice and self.public_url:
					admin_url = self.admin_dashboard_url(chat_id)
					if admin_url:
						self.send_message(
							token,
							chat_id,
							"Нажмите, чтобы посмотреть новые обращения:",
							{"inline_keyboard": [[{
								"text": "Открыть панель обращений",
								"url": admin_url,
							}]]},
						)
			elif command in {"/group", "/settings"}:
				self.send_message(
					token,
					chat_id,
					"Выберите учебную группу на сайте:",
					self.main_keyboard(chat_id),
				)
			elif command == "/schedule":
				current = self.database.get_subscriber(chat_id)
				if current is None:
					self.send_message(
						token,
						chat_id,
						"Сначала выберите группу на сайте:",
						self.main_keyboard(chat_id),
					)
				elif self.public_url:
					self.send_message(
						token,
						chat_id,
						"Откройте расписание на сайте:",
						self.main_keyboard(chat_id, current[0]),
					)
				else:
					self.show_schedule(token, chat_id, current[0])
			elif command == "/help":
				self.send_message(
					token,
					chat_id,
					"Команды: /schedule — расписание, /group — выбрать группу на сайте.",
					self.main_keyboard(chat_id),
				)
			elif text:
				self.send_message(
					token,
					chat_id,
					"Выберите группу на сайте через кнопку «Выбрать группу».",
					self.main_keyboard(chat_id),
				)
			return

		callback = update.get("callback_query")
		if not isinstance(callback, dict):
			return
		callback_id = callback.get("id")
		if isinstance(callback_id, str):
			telegram_request(token, "answerCallbackQuery", {"callback_query_id": callback_id})
		data = str(callback.get("data") or "")
		callback_message = callback.get("message")
		chat = callback_message.get("chat") if isinstance(callback_message, dict) else None
		if not isinstance(chat, dict) or not isinstance(chat.get("id"), int):
			return
		chat_id = chat["id"]
		user = callback.get("from")
		if isinstance(user, dict):
			self.database.remember_user(
				chat_id,
				user.get("username") if isinstance(user.get("username"), str) else None,
				user.get("first_name") if isinstance(user.get("first_name"), str) else None,
				user.get("last_name") if isinstance(user.get("last_name"), str) else None,
			)
		if data == "menu":
			current = self.database.get_subscriber(chat_id)
			self.send_message(
				token,
				chat_id,
				"Меню расписания.",
				self.main_keyboard(chat_id, current[0] if current else None),
			)
		elif data.startswith("day:"):
			parts = data.split(":")
			if len(parts) == 3:
				day_index = self._integer_suffix(parts[2], "")
				self.show_schedule(token, chat_id, parts[1], day_index)

	def _integer_suffix(self, value: str, prefix: str) -> int:
		try:
			return int(value.removeprefix(prefix))
		except ValueError:
			return 0

	def group_name(self, group_id: str) -> str:
		snapshot, _ = self.get_snapshot()
		group = next((item for item in snapshot.groups if item["id"] == group_id), None)
		return group["name"] if group else group_id

	def select_group_from_web(self, selection_token: str, group_id: str) -> dict[str, str] | None:
		snapshot, _ = self.get_snapshot()
		group = next((item for item in snapshot.groups if item["id"] == group_id), None)
		if group is None:
			return None
		if not self.database.complete_group_selection(
			selection_token,
			group["id"],
			group["name"],
		):
			return None
		return group

	def poll_telegram(self, token: str) -> None:
		offset = self.database.get_update_offset()
		while True:
			try:
				response = telegram_request(token, "getUpdates", {
					"offset": offset,
					"timeout": 30,
					"allowed_updates": ["message", "callback_query"],
				})
				updates = response.get("result")
				if not isinstance(updates, list):
					raise RuntimeError("Telegram getUpdates response did not contain an update list")
				for update in updates:
					if not isinstance(update, dict) or not isinstance(update.get("update_id"), int):
						continue
					try:
						self.handle_update(token, update)
					except (OSError, RuntimeError, ValueError, sqlite3.Error):
						LOG.exception("Could not handle Telegram update %s", update["update_id"])
					offset = update["update_id"] + 1
					self.database.set_update_offset(offset)
			except (OSError, RuntimeError, ValueError, sqlite3.Error):
				LOG.exception("Telegram polling failed")
				time.sleep(5)


def create_wsgi_app(service: ScheduleService) -> Flask:
	app = Flask(__name__)
	app.config["MAX_CONTENT_LENGTH"] = 20000
	token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
	webhook_secret = telegram_webhook_secret(token) if token else ""
	static_directory = Path(__file__).with_name("static")
	content_security_policy = (
		"default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
		"img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
		"form-action 'self'"
	)
	feedback_lock = threading.Lock()
	feedback_by_client: dict[str, list[float]] = {}
	feedback_all: list[float] = []

	def feedback_allowed() -> bool:
		# Per-client limit plus a global cap, so spoofed X-Forwarded-For values cannot flood the admins.
		now = time.monotonic()
		client = request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or request.remote_addr or "unknown"
		with feedback_lock:
			feedback_all[:] = [moment for moment in feedback_all if now - moment < 3600]
			for key in [key for key, moments in feedback_by_client.items() if now - moments[-1] >= 600]:
				del feedback_by_client[key]
			recent = [moment for moment in feedback_by_client.get(client, []) if now - moment < 600]
			if len(recent) >= 5 or len(feedback_all) >= 30:
				return False
			recent.append(now)
			feedback_by_client[client] = recent
			feedback_all.append(now)
			return True

	@app.after_request
	def add_security_headers(response: Response) -> Response:
		response.headers.setdefault("X-Content-Type-Options", "nosniff")
		response.headers.setdefault("X-Frame-Options", "DENY")
		response.headers.setdefault("Referrer-Policy", "same-origin")
		if response.mimetype == "text/html":
			response.headers.setdefault("Content-Security-Policy", content_security_policy)
		return response

	@app.errorhandler(ScheduleNotLoaded)
	def schedule_not_loaded(_error: Exception) -> tuple[Any, int]:
		return jsonify({"error": "Расписание ещё загружается. Попробуйте через минуту."}), 503

	@app.get("/")
	def home() -> tuple[str, int, dict[str, str]]:
		return INDEX_HTML, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

	@app.get("/manifest.webmanifest")
	def manifest() -> Any:
		return send_from_directory(
			static_directory,
			"manifest.webmanifest",
			mimetype="application/manifest+json",
			max_age=0,
		)

	@app.get("/service-worker.js")
	def service_worker() -> Any:
		response = send_from_directory(
			static_directory,
			"service-worker.js",
			mimetype="application/javascript",
			max_age=0,
		)
		response.headers["Service-Worker-Allowed"] = "/"
		return response

	@app.get("/icons/icon.svg")
	def app_icon() -> Any:
		return send_from_directory(
			static_directory / "icons",
			"icon.svg",
			mimetype="image/svg+xml",
			max_age=86400,
		)

	@app.get("/icons/<filename>")
	def app_raster_icon(filename: str) -> Any:
		if filename not in {"icon-192.png", "icon-512.png"}:
			return jsonify({"error": "Страница не найдена"}), 404
		return send_from_directory(
			static_directory / "icons",
			filename,
			mimetype="image/png",
			max_age=86400,
		)

	@app.get("/groups")
	def group_selection_page() -> tuple[str, int, dict[str, str]]:
		return GROUP_SELECTION_HTML, 200, {
			"Content-Type": "text/html; charset=utf-8",
			"Cache-Control": "no-store",
		}

	@app.get("/feedback")
	def feedback_page() -> tuple[str, int, dict[str, str]]:
		return FEEDBACK_HTML, 200, {
			"Content-Type": "text/html; charset=utf-8",
			"Cache-Control": "no-store",
		}

	@app.get("/admin")
	def admin_page() -> tuple[str, int, dict[str, str]]:
		return ADMIN_HTML, 200, {
			"Content-Type": "text/html; charset=utf-8",
			"Cache-Control": "no-store",
			"Referrer-Policy": "no-referrer",
		}

	@app.get("/healthz")
	def health() -> tuple[Any, int]:
		return jsonify({"status": "ok"}), 200

	@app.post("/telegram/webhook")
	def telegram_webhook() -> tuple[Any, int]:
		if not token:
			return jsonify({"error": "Telegram bot is not configured"}), 503
		received_secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
		if not hmac.compare_digest(received_secret.encode("utf-8"), webhook_secret.encode("utf-8")):
			return jsonify({"error": "Invalid webhook secret"}), 403
		update = request.get_json(silent=True)
		if not isinstance(update, dict):
			return jsonify({"error": "Invalid Telegram update"}), 400
		try:
			service.handle_update(token, update)
		except Exception:  # noqa: BLE001 - always answer 200 so Telegram does not redeliver the same update forever
			LOG.exception("Could not handle Telegram update %s", update.get("update_id"))
		return jsonify({"ok": True}), 200

	@app.get("/api/groups")
	def groups() -> Any:
		snapshot, updated_at = service.get_snapshot()
		return jsonify({
			"groups": snapshot.groups,
			"timetable": snapshot.timetable_name,
			"updated_at": updated_at,
		})

	@app.post("/api/group-selection")
	def group_selection() -> tuple[Any, int]:
		payload = request.get_json(silent=True)
		if not isinstance(payload, dict):
			return jsonify({"error": "Некорректный запрос"}), 400
		selection_token = payload.get("token")
		group_id = payload.get("group_id")
		if not isinstance(selection_token, str) or not isinstance(group_id, str):
			return jsonify({"error": "Не указана группа или ссылка выбора"}), 400
		group = service.select_group_from_web(selection_token, group_id)
		if group is None:
			return jsonify({"error": "Ссылка выбора недействительна, устарела или группа не найдена"}), 400
		return jsonify({"redirect_url": f"/?{urlencode({'group_id': group['id']})}"}), 200

	@app.post("/api/feedback")
	def create_feedback() -> tuple[Any, int]:
		payload = request.get_json(silent=True)
		if not isinstance(payload, dict):
			return jsonify({"error": "Некорректный запрос"}), 400
		category = payload.get("category")
		message = payload.get("message")
		if (
			not isinstance(category, str)
			or category not in {"suggestion", "bug"}
			or not isinstance(message, str)
			or not 5 <= len(message.strip()) <= 4000
		):
			return jsonify({
				"error": "Выберите тип обращения и введите сообщение длиной от 5 до 4000 символов",
			}), 400
		if not feedback_allowed():
			return jsonify({"error": "Слишком много обращений. Попробуйте позже."}), 429
		feedback_id = service.submit_feedback(category, message.strip())
		return jsonify({"id": feedback_id}), 201

	@app.get("/api/admin/feedback")
	def admin_feedback() -> tuple[Any, int]:
		auth = request.headers.get("Authorization", "")
		admin_token = auth.removeprefix("Bearer ").strip()
		if not auth.startswith("Bearer ") or service.database.admin_session_chat_id(admin_token) is None:
			return jsonify({"error": "Ссылка на панель недействительна или устарела"}), 401
		feedback = service.database.list_feedback()
		service.database.mark_feedback_read([
			int(entry["id"]) for entry in feedback
		])
		return jsonify({"feedback": feedback}), 200

	@app.get("/api/schedule")
	def schedule() -> tuple[Any, int] | Any:
		group_id = request.args.get("group_id", "")
		snapshot, updated_at = service.get_snapshot()
		group = next((item for item in snapshot.groups if item["id"] == group_id), None)
		if group is None:
			return jsonify({"error": "Группа не найдена"}), 404
		return jsonify({
			"group": group,
			"timetable": snapshot.timetable_name,
			"updated_at": updated_at,
			"days": snapshot.days,
			"lessons": snapshot.schedules[group_id],
		})

	@app.get("/api/calendar")
	def calendar() -> Response | tuple[Any, int]:
		group_id = request.args.get("group_id", "")
		try:
			snapshot, _ = service.get_snapshot()
			calendar_data = build_calendar_ics(snapshot, group_id)
		except KeyError:
			return jsonify({"error": "Группа не найдена"}), 404
		except ValueError as error:
			return jsonify({"error": str(error)}), 422
		filename = hashlib.sha256(group_id.encode("utf-8")).hexdigest()[:12]
		response = Response(calendar_data, mimetype="text/calendar")
		response.headers["Content-Type"] = "text/calendar; charset=utf-8"
		response.headers["Content-Disposition"] = (
			f'attachment; filename="tiue-schedule-{filename}.ics"'
		)
		response.headers["Cache-Control"] = "no-store"
		return response

	return app


def register_webhook(token: str, url: str) -> None:
	for attempt in range(1, 6):
		try:
			telegram_request(token, "setWebhook", {
				"url": url,
				"secret_token": telegram_webhook_secret(token),
				"allowed_updates": ["message", "callback_query"],
			})
			LOG.info("Telegram webhook enabled at %s", url)
			return
		except (OSError, RuntimeError, ValueError):
			LOG.exception("Could not register the Telegram webhook (attempt %s of 5)", attempt)
			time.sleep(10 * attempt)
	LOG.error("Giving up on the Telegram webhook; restart the service to try again")


def initialize_service(database_path: str, poll_interval: int) -> ScheduleService:
	if poll_interval < 30:
		raise ValueError("The schedule check interval must be at least 30 seconds")
	database = ScheduleDatabase(
		database_path,
		users_path=os.environ.get("SCHEDULE_USERS_FILE"),
	)
	database.initialize()
	public_url = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
	render_hostname = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip().strip("/")
	if not public_url and render_hostname:
		public_url = f"https://{render_hostname}"
	service = ScheduleService(
		database,
		poll_interval,
		public_url=public_url,
	)
	snapshot: ScheduleSnapshot | None = None
	startup_changes: list[dict[str, str]] = []
	try:
		snapshot = fetch_current_schedule()
		service.set_snapshot(snapshot)
		startup_changes = database.save_snapshots(snapshot)
		LOG.info(
			"Loaded %s groups from %s",
			len(snapshot.groups),
			snapshot.timetable_name,
		)
	except (OSError, RuntimeError, ValueError):
		LOG.exception("EduPage is unavailable at startup; the service keeps retrying in the background")

	threading.Thread(target=service.poll_for_changes, daemon=True, name="schedule-poller").start()
	token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
	if token:
		if startup_changes and snapshot is not None:
			threading.Thread(
				target=service.notify_changes,
				args=(startup_changes, snapshot),
				daemon=True,
				name="startup-notifications",
			).start()
		if service.public_url:
			threading.Thread(
				target=register_webhook,
				args=(token, f"{service.public_url}/telegram/webhook"),
				daemon=True,
				name="telegram-webhook",
			).start()
		else:
			LOG.warning("No public URL configured; using Telegram long polling")
			threading.Thread(
				target=service.poll_telegram,
				args=(token,),
				daemon=True,
				name="telegram-poller",
			).start()
	else:
		LOG.warning("TELEGRAM_BOT_TOKEN is not set; the website runs without Telegram notifications")
	return service


def run_service(host: str, port: int, database_path: str, poll_interval: int) -> None:
	service = initialize_service(database_path, poll_interval)
	app = create_wsgi_app(service)
	LOG.info("Schedule website is available at http://%s:%s", host, port)
	try:
		app.run(host=host, port=port, threaded=True, use_reloader=False)
	except KeyboardInterrupt:
		LOG.info("Stopping schedule service")


def main() -> None:
	cli = argparse.ArgumentParser(description="TIUE timetable website and Telegram bot.")
	cli.add_argument("--serve", action="store_true", help="Kept for compatibility; the service always runs")
	cli.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"), help="Website bind address")
	cli.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")), help="Website port")
	cli.add_argument(
		"--database",
		default=os.environ.get("SCHEDULE_DATABASE", str(Path(__file__).with_name("schedule.sqlite3"))),
		help="SQLite database path",
	)
	cli.add_argument(
		"--poll-interval",
		type=int,
		default=int(os.environ.get("POLL_INTERVAL", "600")),
		help="Seconds between timetable checks (minimum 30)",
	)
	args = cli.parse_args()
	logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
	run_service(args.host, args.port, args.database, args.poll_interval)


if __name__ == "__main__":
	main()
