import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from task import (
	ScheduleDatabase,
	ScheduleService,
	ScheduleSnapshot,
	TelegramError,
	build_calendar_ics,
	build_schedule_snapshot,
	create_wsgi_app,
	telegram_webhook_secret,
	translate_subject,
)


class RenderApplicationTests(unittest.TestCase):
	def setUp(self) -> None:
		self.database_directory = tempfile.TemporaryDirectory()
		self.addCleanup(self.database_directory.cleanup)
		database = ScheduleDatabase(f"{self.database_directory.name}/schedule.sqlite3")
		database.initialize()
		service = ScheduleService(
			database,
			poll_interval=600,
			public_url="https://schedule-project.onrender.com",
		)
		service.set_snapshot(ScheduleSnapshot(
			timetable_id="30",
			timetable_name="Current timetable",
			groups=[{"id": "*1", "name": "EB-26-01"}],
			days=["Понедельник"],
			schedules={"*1": [[{
				"period": "1",
				"start": "08:30",
				"end": "09:50",
				"subject": "Math",
				"teacher": "Teacher",
				"room": "101",
				"group": "",
			}]]},
			signatures={"*1": "signature"},
		))
		self.service = service
		self.client = create_wsgi_app(service).test_client()

	def test_render_health_check(self) -> None:
		response = self.client.get("/healthz")

		self.assertEqual(response.status_code, 200)
		self.assertEqual(response.json, {"status": "ok"})

	def test_groups_and_schedule_endpoints(self) -> None:
		groups = self.client.get("/api/groups")
		schedule = self.client.get("/api/schedule?group_id=%2A1")

		self.assertEqual(groups.status_code, 200)
		self.assertEqual(groups.json["groups"], [{"id": "*1", "name": "EB-26-01"}])
		self.assertEqual(schedule.status_code, 200)
		self.assertEqual(schedule.json["lessons"][0][0]["subject"], "Math")

	def test_schedule_pages_include_responsive_modern_layout(self) -> None:
		home = self.client.get("/")
		home_html = home.get_data(as_text=True)
		group_selection = self.client.get("/groups")

		self.assertIn('name="viewport"', home_html)
		self.assertIn("prefers-reduced-motion", home_html)
		self.assertIn("Расписание занятий", home_html)
		self.assertIn('href="https://t.me/morkva_aa"', home_html)
		self.assertIn("Связаться с разработчиком", home_html)
		self.assertIn('href="/feedback?category=suggestion"', home_html)
		self.assertIn('href="/feedback?category=bug"', home_html)
		self.assertIn('id="site-menu"', home_html)
		self.assertIn('id="menu-open"', home_html)
		self.assertIn("Установить расписание", home_html)
		self.assertIn("Это нужно сделать только один раз", home_html)
		self.assertIn('id="install-telegram-ios-help"', home_html)
		self.assertIn("Открыть в Safari", home_html)
		self.assertIn('id="install-telegram-android-help"', home_html)
		self.assertIn("Открыть в Chrome", home_html)
		self.assertIn('id="install-android-help"', home_html)
		self.assertIn("Добавить на главный экран", home_html)
		self.assertIn('id="copy-install-address"', home_html)
		self.assertIn("navigator.clipboard.writeText(installAddress.value)", home_html)
		self.assertIn('const openedFromTelegram = /Telegram/i.test(userAgent)', home_html)
		self.assertIn('const androidDevice = /android/i.test(userAgent)', home_html)
		self.assertIn('nav id="days" aria-label="Дни недели">\n      <button class="today-button" id="today-button"', home_html)
		self.assertNotIn('class="schedule-actions"', home_html)
		self.assertIn('versionLine.textContent = `Обновлено ${currentSchedule.updated_at}`', home_html)
		header = home_html.split("</header>", maxsplit=1)[0]
		self.assertIn("Связаться с разработчиком", header)
		self.assertNotIn('href="/feedback?category=suggestion"', header)
		self.assertNotIn('href="/feedback?category=bug"', header)
		self.assertNotIn('id="install-app"', header)
		self.assertIn('id="group"', group_selection.get_data(as_text=True))
		self.assertIn("Персональное расписание", group_selection.get_data(as_text=True))

	def test_home_page_includes_student_shortcuts_and_install_support(self) -> None:
		home = self.client.get("/").get_data(as_text=True)

		for expected in (
			'id="next-title"',
			'id="calendar-link"',
			'Добавить в календарь (.ics)',
			'calendarLink.href = `/api/calendar?',
			'function countdownText(totalMinutes)',
			'countdownText(minutesUntil)',
			'id="connection-status"',
			'X-TIUE-Offline',
			'id="schedule-search"',
			'id="today-button"',
			"/manifest.webmanifest",
			"/service-worker.js",
			"beforeinstallprompt",
		):
			with self.subTest(expected=expected):
				self.assertIn(expected, home)

	def test_pwa_assets_are_served(self) -> None:
		manifest = self.client.get("/manifest.webmanifest")
		service_worker = self.client.get("/service-worker.js")
		icon = self.client.get("/icons/icon.svg")
		raster_icon = self.client.get("/icons/icon-192.png")

		self.assertEqual(manifest.status_code, 200)
		self.assertEqual(manifest.json["display"], "standalone")
		self.assertIn(
			{"src": "/icons/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
			manifest.json["icons"],
		)
		self.assertEqual(service_worker.status_code, 200)
		self.assertEqual(service_worker.headers["Service-Worker-Allowed"], "/")
		self.assertIn("cache.match", service_worker.get_data(as_text=True))
		self.assertIn('headers.set("X-TIUE-Offline", "true")', service_worker.get_data(as_text=True))
		self.assertEqual(icon.status_code, 200)
		self.assertEqual(raster_icon.status_code, 200)
		manifest.close()
		service_worker.close()
		icon.close()
		raster_icon.close()

	def test_calendar_export_has_weekly_events_for_selected_group(self) -> None:
		calendar = build_calendar_ics(self.service.get_snapshot()[0], "*1")

		self.assertIn("BEGIN:VCALENDAR\r\n", calendar)
		self.assertIn("SUMMARY:Math\r\n", calendar)
		self.assertIn("LOCATION:101\r\n", calendar)
		self.assertIn("RRULE:FREQ=WEEKLY;UNTIL=", calendar)
		self.assertIn("DTSTART:", calendar)
		self.assertTrue(calendar.endswith("END:VCALENDAR\r\n"))
		self.assertEqual(
			self.client.get("/api/calendar?group_id=missing").status_code,
			404,
		)
		response = self.client.get("/api/calendar?group_id=%2A1")
		self.assertEqual(response.status_code, 200)
		self.assertTrue(response.headers["Content-Type"].startswith("text/calendar"))
		self.assertIn("attachment;", response.headers["Content-Disposition"])

	def test_calendar_export_rejects_partial_lesson_times(self) -> None:
		snapshot, _ = self.service.get_snapshot()
		lesson = snapshot.schedules["*1"][0][0]
		lesson["end"] = ""

		response = self.client.get("/api/calendar?group_id=%2A1")

		self.assertEqual(response.status_code, 422)
		self.assertIn("не указано начало или окончание", response.json["error"])

	def test_feedback_is_saved_notified_and_admin_api_requires_session(self) -> None:
		self.assertEqual(self.client.get("/feedback").status_code, 200)
		self.assertEqual(self.client.get("/admin").status_code, 200)
		database = self.service.database
		self.assertTrue(database.start_admin_login(42))
		self.assertEqual(database.verify_admin_password(42, "secret", "secret"), "success")
		admin_token = database.create_admin_session(42)
		self.assertIsNotNone(admin_token)

		self.assertEqual(self.client.get("/api/admin/feedback").status_code, 401)
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "test-token"}), \
				patch("task.telegram_request") as telegram_call:
			response = self.client.post(
				"/api/feedback",
				json={"category": "suggestion", "message": "Please add a week view."},
			)

		self.assertEqual(response.status_code, 201)
		self.assertEqual(database.unread_feedback_count(), 1)
		self.assertEqual(telegram_call.call_count, 1)
		self.assertEqual(telegram_call.call_args.args[2]["chat_id"], 42)
		admin_response = self.client.get(
			"/api/admin/feedback",
			headers={"Authorization": f"Bearer {admin_token}"},
		)
		self.assertEqual(admin_response.status_code, 200)
		self.assertEqual(admin_response.json["feedback"][0]["message"], "Please add a week view.")
		self.assertEqual(database.unread_feedback_count(), 0)

	def test_feedback_rejects_invalid_categories_and_short_messages(self) -> None:
		for payload in (
			{"category": ["bug"], "message": "A valid report."},
			{"category": "other", "message": "A valid report."},
			{"category": "bug", "message": "no"},
		):
			with self.subTest(payload=payload):
				self.assertEqual(
					self.client.post("/api/feedback", json=payload).status_code,
					400,
				)

	def test_feedback_accepts_maximum_length_utf8_message(self) -> None:
		message = "я" * 4000
		with patch.object(self.service, "notify_feedback") as notify_feedback:
			response = self.client.post(
				"/api/feedback",
				data=json.dumps(
					{"category": "bug", "message": message},
					ensure_ascii=False,
				),
				content_type="application/json",
			)

		self.assertEqual(response.status_code, 201)
		self.assertEqual(self.service.database.list_feedback()[0]["message"], message)
		notify_feedback.assert_called_once_with(1, "bug", message)
		self.assertEqual(
			self.client.post(
				"/api/feedback",
				data=json.dumps(
					{"category": "bug", "message": message + "я"},
					ensure_ascii=False,
				),
				content_type="application/json",
			).status_code,
			400,
		)

	def test_admin_password_login_and_start_show_new_feedback(self) -> None:
		self.service.database.add_feedback("bug", "A layout problem")
		with patch.dict("os.environ", {"ADMIN_PASSWORD": "secret"}), \
				patch("task.telegram_request") as telegram_call:
			self.service.handle_update("test-token", {
				"message": {
					"chat": {"id": 42, "type": "private"},
					"from": {"id": 42},
					"text": "/admin",
				},
			})
			self.service.handle_update("test-token", {
				"message": {
					"chat": {"id": 42, "type": "private"},
					"from": {"id": 42},
					"text": "secret",
				},
			})
			self.service.handle_update("test-token", {
				"message": {
					"chat": {"id": 42, "type": "private"},
					"from": {"id": 42},
					"text": "/start",
				},
			})

		self.assertTrue(self.service.database.is_admin(42))
		self.assertIn("Введите пароль", telegram_call.call_args_list[0].args[2]["text"])
		self.assertIn("Пароль принят", telegram_call.call_args_list[1].args[2]["text"])
		self.assertIn("Новых обращений: 1", telegram_call.call_args_list[1].args[2]["text"])
		self.assertIn("Новых обращений: 1", telegram_call.call_args_list[2].args[2]["text"])
		self.assertIn("Нажмите", telegram_call.call_args_list[3].args[2]["text"])
		self.assertEqual(
			telegram_call.call_args_list[3].args[2]["reply_markup"]["inline_keyboard"][0][0]["text"],
			"Открыть панель обращений",
		)

	def test_admin_password_attempts_are_limited(self) -> None:
		database = self.service.database
		self.assertTrue(database.start_admin_login(42))
		for attempt in range(5):
			result = database.verify_admin_password(42, "incorrect", "secret")
			self.assertEqual(result, "locked" if attempt == 4 else "invalid")
		self.assertFalse(database.start_admin_login(42))

	def test_group_selection_page_uses_dropdown_and_redirects_after_selection(self) -> None:
		page = self.client.get("/groups")
		selection_token = self.service.database.create_group_selection_token(42)
		response = self.client.post(
			"/api/group-selection",
			json={"token": selection_token, "group_id": "*1"},
		)

		self.assertEqual(page.status_code, 200)
		self.assertIn('<select id="group"', page.get_data(as_text=True))
		self.assertEqual(response.status_code, 200)
		self.assertEqual(
			response.json["redirect_url"],
			"/?group_id=%2A1",
		)
		self.assertEqual(self.service.database.get_subscriber(42), ("*1", True))
		self.assertEqual(
			self.client.post(
				"/api/group-selection",
				json={"token": selection_token, "group_id": "*1"},
			).status_code,
			400,
		)

	def test_group_selection_rejects_unknown_groups_without_consuming_token(self) -> None:
		selection_token = self.service.database.create_group_selection_token(42)

		unknown_response = self.client.post(
			"/api/group-selection",
			json={"token": selection_token, "group_id": "missing"},
		)
		valid_response = self.client.post(
			"/api/group-selection",
			json={"token": selection_token, "group_id": "*1"},
		)

		self.assertEqual(unknown_response.status_code, 400)
		self.assertEqual(valid_response.status_code, 200)

	def test_unknown_group_returns_not_found(self) -> None:
		response = self.client.get("/api/schedule?group_id=missing")

		self.assertEqual(response.status_code, 404)

	def test_schedule_subjects_are_shown_in_russian(self) -> None:
		tables = {
			"classes": [{"id": "*1", "name": "EB-26-01"}],
			"days": [{"name": "Понедельник"}],
			"subjects": [{"id": "subject-1", "name": "Academic English and Study Skills"}],
			"periods": [{
				"period": "1",
				"name": "1",
				"starttime": "08:30",
				"endtime": "09:50",
			}],
			"lessons": [{
				"id": "lesson-1",
				"subjectid": "subject-1",
				"classids": ["*1"],
			}],
			"cards": [{
				"lessonid": "lesson-1",
				"days": "1",
				"period": "1",
			}],
		}

		snapshot = build_schedule_snapshot(tables, "30", "Current timetable")

		self.assertEqual(
			snapshot.schedules["*1"][0][0]["subject"],
			"Академический английский и навыки учебной деятельности",
		)
		self.assertEqual(
			translate_subject("Biznes samaradorligini o’lchash (seminar)"),
			"Измерение эффективности бизнеса (семинар)",
		)
		self.assertEqual(
			translate_subject("Основы программирования (lecture)"),
			"Основы программирования (лекция)",
		)

	def test_main_keyboard_opens_site_with_selected_group(self) -> None:
		keyboard = self.service.main_keyboard(42, "*1")["inline_keyboard"]
		buttons = [button for row in keyboard for button in row]
		by_text = {button["text"]: button for button in buttons}

		self.assertEqual(
			set(by_text),
			{"Расписание", "Выбрать группу", "Открыть сайт"},
		)
		self.assertEqual(
			by_text["Расписание"]["url"],
			"https://schedule-project.onrender.com/?group_id=%2A1",
		)
		self.assertEqual(
			by_text["Открыть сайт"]["url"],
			"https://schedule-project.onrender.com",
		)
		selection_url = urlsplit(by_text["Выбрать группу"]["url"])
		self.assertEqual(selection_url.path, "/groups")
		self.assertTrue(parse_qs(selection_url.fragment)["token"][0])
		self.assertNotIn("callback_data", by_text["Выбрать группу"])

	def test_webhook_rejects_requests_without_the_secret(self) -> None:
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "test-token"}):
			client = create_wsgi_app(ScheduleService(
				ScheduleDatabase(":memory:"),
				poll_interval=600,
			)).test_client()

		response = client.post("/telegram/webhook", json={"update_id": 1})

		self.assertEqual(response.status_code, 403)

	def test_webhook_passes_authenticated_update_to_bot(self) -> None:
		token = "test-token"
		service = ScheduleService(ScheduleDatabase(":memory:"), poll_interval=600)
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": token}):
			client = create_wsgi_app(service).test_client()
		update = {"update_id": 1, "message": {"text": "/start"}}

		with patch.object(service, "handle_update") as handle_update:
			response = client.post(
				"/telegram/webhook",
				json=update,
				headers={"X-Telegram-Bot-Api-Secret-Token": telegram_webhook_secret(token)},
			)

		self.assertEqual(response.status_code, 200)
		handle_update.assert_called_once_with(token, update)

	def test_start_greets_new_users(self) -> None:
		service = self.service
		with patch.object(service.database, "get_subscriber", return_value=None), \
				patch("task.telegram_request") as telegram_call:
			service.handle_update("test-token", {
				"message": {"chat": {"id": 42}, "text": "/start"},
			})

		message = telegram_call.call_args.args[2]["text"]
		self.assertIn("Привет!", message)
		self.assertIn("выбор откроется на сайте", message)
		buttons = [
			button
			for row in telegram_call.call_args.args[2]["reply_markup"]["inline_keyboard"]
			for button in row
		]
		self.assertEqual(
			[button["text"] for button in buttons],
			["Расписание", "Выбрать группу", "Открыть сайт"],
		)

	def test_group_selection_link_is_bound_to_subscriber_and_survives_restart(self) -> None:
		service = self.service
		service.database.remember_user(42, "student42", "Alex", "Student")
		selection_token = service.database.create_group_selection_token(42)
		selected_group = service.select_group_from_web(selection_token, "*1")

		self.assertEqual(selected_group, {"id": "*1", "name": "EB-26-01"})
		self.assertEqual(service.database.get_subscriber(42), ("*1", True))
		self.assertEqual(
			service.select_group_from_web(selection_token, "*1"),
			None,
		)
		with sqlite3.connect(service.database.path) as connection:
			row = connection.execute(
				"""
				SELECT username, first_name, last_name, group_name, group_selected_at
				FROM subscribers WHERE chat_id = ?
				""",
				(42,),
			).fetchone()
		self.assertEqual(
			row[:4],
			("student42", "Alex", "Student", "EB-26-01"),
		)
		self.assertTrue(row[4].endswith("+00:00"))

		reopened_database = ScheduleDatabase(service.database.path)
		reopened_database.initialize()
		self.assertEqual(reopened_database.get_subscriber(42), ("*1", True))

	def test_existing_subscriber_database_is_migrated_without_losing_group(self) -> None:
		with tempfile.TemporaryDirectory() as directory:
			database_path = f"{directory}/legacy.sqlite3"
			with sqlite3.connect(database_path) as connection:
				connection.execute(
					"""
					CREATE TABLE subscribers (
						chat_id INTEGER PRIMARY KEY,
						group_id TEXT NOT NULL,
						notifications_enabled INTEGER NOT NULL DEFAULT 1
					)
					"""
				)
				connection.execute(
					"INSERT INTO subscribers (chat_id, group_id) VALUES (?, ?)",
					(42, "*1"),
				)

			database = ScheduleDatabase(database_path)
			database.initialize()

			self.assertEqual(database.get_subscriber(42), ("*1", True))
			database.remember_user(42, "student42", "Alex", "Student")
			with sqlite3.connect(database_path) as connection:
				row = connection.execute(
					"SELECT username, first_name, group_id FROM subscribers WHERE chat_id = ?",
					(42,),
				).fetchone()
			self.assertEqual(row, ("student42", "Alex", "*1"))

	def test_user_groups_are_saved_in_chat_id_order_and_restored_from_json(self) -> None:
		with tempfile.TemporaryDirectory() as directory:
			users_path = f"{directory}/users.json"
			database = ScheduleDatabase(f"{directory}/first.sqlite3", users_path)
			database.initialize()
			database.set_group(42, "*1", "EB-26-01")
			database.set_group(7, "*1", "EB-26-01")

			users = json.loads(Path(users_path).read_text(encoding="utf-8"))
			self.assertEqual([user["chat_id"] for user in users], [7, 42])

			restarted_database = ScheduleDatabase(
			f"{directory}/restarted.sqlite3",
			users_path,
			)
			restarted_database.initialize()
			self.assertEqual(restarted_database.get_subscriber(7), ("*1", True))
			self.assertEqual(restarted_database.get_subscriber(42), ("*1", True))

			restarted_service = ScheduleService(restarted_database, poll_interval=600)
			restarted_service.set_snapshot(self.service.get_snapshot()[0])
			with patch("task.telegram_request") as telegram_call:
				restarted_service.handle_update("test-token", {
					"message": {"chat": {"id": 7}, "text": "/start"},
				})
			self.assertIn("Ваша группа: EB-26-01", telegram_call.call_args.args[2]["text"])

	def test_non_ascii_admin_password_does_not_crash(self) -> None:
		database = self.service.database
		self.assertTrue(database.start_admin_login(42))
		self.assertEqual(database.verify_admin_password(42, "пароль", "secret"), "invalid")
		self.assertFalse(database.is_admin(42))
		self.assertEqual(database.verify_admin_password(42, "секрет", "секрет") != "invalid", True)
		self.assertTrue(database.is_admin(42))

	def test_webhook_always_answers_200_even_if_the_bot_fails(self) -> None:
		token = "test-token"
		service = ScheduleService(ScheduleDatabase(":memory:"), poll_interval=600)
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": token}):
			client = create_wsgi_app(service).test_client()
		with patch.object(service, "handle_update", side_effect=RuntimeError("boom")):
			response = client.post(
				"/telegram/webhook",
				json={"update_id": 1},
				headers={"X-Telegram-Bot-Api-Secret-Token": telegram_webhook_secret(token)},
			)
		self.assertEqual(response.status_code, 200)

	def test_webhook_rejects_non_ascii_secret_without_server_error(self) -> None:
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "test-token"}):
			client = create_wsgi_app(ScheduleService(ScheduleDatabase(":memory:"), poll_interval=600)).test_client()
		response = client.post(
			"/telegram/webhook",
			json={"update_id": 1},
			headers={"X-Telegram-Bot-Api-Secret-Token": "\u00e9\u00e8"},
		)
		self.assertEqual(response.status_code, 403)

	def test_api_answers_503_until_the_schedule_is_loaded(self) -> None:
		service = ScheduleService(ScheduleDatabase(":memory:"), poll_interval=600)
		client = create_wsgi_app(service).test_client()
		self.assertEqual(client.get("/api/groups").status_code, 503)
		self.assertEqual(client.get("/api/schedule?group_id=%2A1").status_code, 503)
		self.assertEqual(client.get("/healthz").status_code, 200)

	def test_unknown_subject_keeps_its_original_name(self) -> None:
		self.assertEqual(translate_subject("Quantum Gardening"), "Quantum Gardening")
		self.assertEqual(translate_subject("Quantum Gardening (L)"), "Quantum Gardening (лекция)")

	def test_feedback_is_rate_limited(self) -> None:
		payload = {"category": "bug", "message": "Something is broken"}
		with patch.object(self.service, "notify_feedback", return_value=False):
			statuses = [self.client.post("/api/feedback", json=payload).status_code for _ in range(6)]
		self.assertEqual(statuses, [201, 201, 201, 201, 201, 429])

	def test_security_headers_are_sent(self) -> None:
		response = self.client.get("/")
		self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
		self.assertEqual(response.headers["X-Frame-Options"], "DENY")
		self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])
		self.assertEqual(self.client.get("/admin").headers["Referrer-Policy"], "no-referrer")

	def test_calendar_event_ids_are_stable_between_downloads(self) -> None:
		first = self.client.get("/api/calendar?group_id=%2A1")
		second = self.client.get("/api/calendar?group_id=%2A1")
		uids = lambda response: [line for line in response.get_data(as_text=True).splitlines() if line.startswith("UID:")]
		self.assertTrue(uids(first))
		self.assertEqual(uids(first), uids(second))

	def test_blocked_bot_disables_notifications_for_that_chat(self) -> None:
		service = self.service
		service.database.set_group(42, "*1", "EB-26-01")
		snapshot, _updated_at = service.get_snapshot()
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "test-token"}), \
				patch("task.time.sleep"), \
				patch("task.telegram_request", side_effect=TelegramError("blocked", 403)):
			service.notify_group({"id": "*1", "name": "EB-26-01"}, snapshot)
		self.assertEqual(service.database.subscribers_for_group("*1"), [])

	def test_rate_limited_notification_is_retried_once(self) -> None:
		service = self.service
		service.database.set_group(42, "*1", "EB-26-01")
		snapshot, _updated_at = service.get_snapshot()
		responses = [TelegramError("slow down", 429, 1), {"ok": True}]
		with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "test-token"}), \
				patch("task.time.sleep") as sleep, \
				patch("task.telegram_request", side_effect=responses) as telegram_call:
			service.notify_group({"id": "*1", "name": "EB-26-01"}, snapshot)
		self.assertEqual(telegram_call.call_count, 2)
		sleep.assert_any_call(1)


	def test_poller_loads_schedule_quickly_after_a_failed_start(self) -> None:
		database = ScheduleDatabase(f"{self.database_directory.name}/poller.sqlite3")
		database.initialize()
		service = ScheduleService(database, poll_interval=600)
		snapshot, _updated_at = self.service.get_snapshot()
		with patch("task.fetch_current_schedule", return_value=snapshot), \
				patch("task.time.sleep", side_effect=[None, KeyboardInterrupt]) as sleep:
			with self.assertRaises(KeyboardInterrupt):
				service.poll_for_changes()
		self.assertEqual(sleep.call_args_list[0].args, (30,))
		self.assertEqual(sleep.call_args_list[1].args, (600,))
		self.assertEqual(service.get_snapshot()[0].timetable_id, "30")


if __name__ == "__main__":
	unittest.main()
