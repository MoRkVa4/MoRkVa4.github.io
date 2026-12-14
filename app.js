const TIME_ZONE = "Asia/Tashkent";
const groupSelect = document.querySelector("#group-select");
const daysNav = document.querySelector("#days");
const lessonsSection = document.querySelector("#lessons");
const searchInput = document.querySelector("#schedule-search");
const todayButton = document.querySelector("#today-button");
const connectionStatus = document.querySelector("#connection-status");
const versionLine = document.querySelector("#version");
const nextTitle = document.querySelector("#next-title");
const nextDetail = document.querySelector("#next-detail");
const SCHEDULE_REFRESH_INTERVAL_MS = 90 * 60 * 1000;

let data;
let currentSchedule;
let currentDay = 0;
let todayOnly = false;
let installPrompt;
let lastScheduleRefresh = 0;

const weekdayPrefixes = [
  ["понедель", "dushan", "monday", "mon"],
  ["вторник", "seshan", "tuesday", "tue"],
  ["сред", "chorshan", "wednesday", "wed"],
  ["четверг", "payshan", "thursday", "thu"],
  ["пятниц", "juma", "friday", "fri"],
  ["суббот", "shanba", "saturday", "sat"],
  ["воскрес", "yakshan", "sunday", "sun"]
];

function weekdayIndex(name, fallback) {
  const normalized = String(name || "").trim().toLocaleLowerCase("ru-RU");
  const day = weekdayPrefixes.findIndex((prefixes) => prefixes.some((prefix) => normalized.startsWith(prefix)));
  return day >= 0 ? day : fallback;
}

function tashkentNow() {
  const parts = new Intl.DateTimeFormat("en-GB", {
    timeZone: TIME_ZONE,
    weekday: "short",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23"
  }).formatToParts(new Date());
  const values = Object.fromEntries(parts.map(({type, value}) => [type, value]));
  const weekday = new Date(Date.UTC(Number(values.year), Number(values.month) - 1, Number(values.day))).getUTCDay();
  return {
    date: `${values.year}-${values.month}-${values.day}`,
    weekday: weekday === 0 ? 6 : weekday - 1,
    minutes: Number(values.hour) * 60 + Number(values.minute)
  };
}

function showError(error) {
  lessonsSection.replaceChildren();
  const message = document.createElement("p");
  message.className = "error";
  message.textContent = `Не удалось загрузить расписание: ${error.message}`;
  lessonsSection.append(message);
  versionLine.textContent = "Расписание недоступно";
}

function validateSchedule(payload) {
  if (!payload || !Array.isArray(payload.groups) || !Array.isArray(payload.days) || !payload.schedules) {
    throw new Error("Файл schedule.json имеет неверный формат.");
  }
  if (!payload.groups.every((group) => group && typeof group.id === "string" && typeof group.name === "string")) {
    throw new Error("В расписании есть некорректный список групп.");
  }
  return payload;
}

function updateConnectionStatus(isOfflineCopy = false) {
  if (isOfflineCopy || !navigator.onLine) {
    connectionStatus.textContent = "Нет подключения к сети. Показана сохранённая копия расписания.";
    connectionStatus.hidden = false;
  } else {
    connectionStatus.hidden = true;
  }
}

function updateNextClass() {
  if (!currentSchedule) return;
  const now = tashkentNow();
  const candidates = [];
  let inProgress;

  currentSchedule.lessons.forEach((lessons, dayIndex) => {
    const weekday = weekdayIndex(currentSchedule.days[dayIndex], dayIndex);
    lessons.forEach((lesson) => {
      if (!/^\d{2}:\d{2}$/.test(lesson.start) || !/^\d{2}:\d{2}$/.test(lesson.end)) return;
      const startMinutes = Number(lesson.start.slice(0, 2)) * 60 + Number(lesson.start.slice(3));
      const endMinutes = Number(lesson.end.slice(0, 2)) * 60 + Number(lesson.end.slice(3));
      const endTotal = endMinutes <= startMinutes ? endMinutes + 1440 : endMinutes;
      let daysUntil = (weekday - now.weekday + 7) % 7;
      if (daysUntil === 0 && startMinutes <= now.minutes && endTotal > now.minutes) {
        inProgress = {lesson, endMinutes: endTotal % 1440};
        return;
      }
      if (daysUntil === 0 && startMinutes <= now.minutes) daysUntil = 7;
      candidates.push({lesson, day: currentSchedule.days[dayIndex], daysUntil, startMinutes});
    });
  });

  if (inProgress) {
    const endTime = `${String(Math.floor(inProgress.endMinutes / 60)).padStart(2, "0")}:${String(inProgress.endMinutes % 60).padStart(2, "0")}`;
    nextTitle.textContent = `Сейчас идёт: ${inProgress.lesson.subject}`;
    nextDetail.textContent = `До ${endTime}${inProgress.lesson.room ? ` · ${inProgress.lesson.room}` : ""}`;
    return;
  }
  candidates.sort((a, b) => a.daysUntil - b.daysUntil || a.startMinutes - b.startMinutes);
  if (!candidates.length) {
    nextTitle.textContent = "В расписании нет времени занятий";
    nextDetail.textContent = "";
    return;
  }
  const next = candidates[0];
  const dayLabel = next.daysUntil === 0 ? "Сегодня" : next.daysUntil === 1 ? "Завтра" : next.day;
  const minutesUntil = next.daysUntil * 1440 + next.startMinutes - now.minutes;
  const countdown = minutesUntil < 60
    ? `через ${minutesUntil} мин.`
    : minutesUntil < 1440
      ? `через ${Math.floor(minutesUntil / 60)} ч. ${minutesUntil % 60} мин.`
      : `через ${Math.floor(minutesUntil / 1440)} дн.`;
  nextTitle.textContent = next.lesson.subject;
  nextDetail.textContent = `${dayLabel} · ${next.lesson.start}${next.lesson.room ? ` · ${next.lesson.room}` : ""} · ${countdown}`;
}

function renderLessons() {
  daysNav.replaceChildren(todayButton);
  currentSchedule.days.forEach((day, index) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = day;
    button.classList.toggle("active", !searchInput.value.trim() && !todayOnly && index === currentDay);
    button.hidden = todayOnly && currentDay >= 0 && index !== currentDay;
    button.addEventListener("click", () => {
      currentDay = index;
      todayOnly = false;
      renderLessons();
    });
    daysNav.append(button);
  });
  todayButton.classList.toggle("active", todayOnly);
  todayButton.setAttribute("aria-pressed", String(todayOnly));
  lessonsSection.replaceChildren();

  const query = searchInput.value.trim().toLocaleLowerCase("ru-RU");
  const now = tashkentNow();
  const items = query
    ? currentSchedule.lessons.flatMap((lessons, dayIndex) => lessons
      .filter((lesson) => [lesson.subject, lesson.teacher, lesson.room, lesson.group]
        .some((value) => String(value || "").toLocaleLowerCase("ru-RU").includes(query)))
      .map((lesson) => ({
        lesson,
        day: currentSchedule.days[dayIndex],
        daysUntil: (weekdayIndex(currentSchedule.days[dayIndex], dayIndex) - now.weekday + 7) % 7
      })))
      .sort((a, b) => a.daysUntil - b.daysUntil || a.lesson.start.localeCompare(b.lesson.start))
    : todayOnly && currentDay < 0
      ? []
      : (currentSchedule.lessons[currentDay] || []).map((lesson) => ({lesson, day: "", daysUntil: 0}));

  if (!items.length) {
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

  items.forEach(({lesson, day, daysUntil}) => {
    const card = document.createElement("article");
    card.className = "lesson";
    if (day) {
      const dayLabel = document.createElement("p");
      dayLabel.className = "lesson-day";
      dayLabel.textContent = daysUntil === 0 ? `Сегодня · ${day}` : daysUntil === 1 ? `Завтра · ${day}` : day;
      card.append(dayLabel);
    }
    const head = document.createElement("div");
    head.className = "lesson-head";
    const subject = document.createElement("h2");
    subject.textContent = lesson.subject || "Занятие";
    const period = document.createElement("span");
    period.className = "period";
    period.textContent = `${lesson.period || ""} пара${lesson.start ? ` · ${lesson.start}–${lesson.end}` : ""}`;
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

function escapeIcal(value) {
  return String(value || "")
    .replace(/\\/g, "\\\\")
    .replace(/\r\n|\n|\r/g, "\\n")
    .replace(/,/g, "\\,")
    .replace(/;/g, "\\;");
}

function utcIcalDate(localDate, time) {
  const [year, month, day] = localDate.split("-").map(Number);
  const [hours, minutes] = time.split(":").map(Number);
  const utc = new Date(Date.UTC(year, month - 1, day, hours - 5, minutes));
  return `${utc.getUTCFullYear()}${String(utc.getUTCMonth() + 1).padStart(2, "0")}${String(utc.getUTCDate()).padStart(2, "0")}T${String(utc.getUTCHours()).padStart(2, "0")}${String(utc.getUTCMinutes()).padStart(2, "0")}00Z`;
}

function addDays(date, count) {
  const [year, month, day] = date.split("-").map(Number);
  const next = new Date(Date.UTC(year, month - 1, day + count));
  return `${next.getUTCFullYear()}-${String(next.getUTCMonth() + 1).padStart(2, "0")}-${String(next.getUTCDate()).padStart(2, "0")}`;
}

function downloadCalendar() {
  const group = data.groups.find((item) => item.id === groupSelect.value);
  if (!group || !currentSchedule) return;
  const now = tashkentNow();
  const today = now.date;
  const untilDate = addDays(today, 90);
  const lines = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//TIUE Student Schedule//RU",
    "CALSCALE:GREGORIAN", "METHOD:PUBLISH", `X-WR-CALNAME:${escapeIcal(`Расписание ${group.name}`)}`
  ];

  currentSchedule.lessons.forEach((lessons, dayIndex) => {
    const weekday = weekdayIndex(currentSchedule.days[dayIndex], dayIndex);
    if (weekday < 0 || weekday > 6) return;
    let firstDate = today;
    const daysAhead = (weekday - now.weekday + 7) % 7;
    firstDate = addDays(today, daysAhead);
    lessons.forEach((lesson, lessonIndex) => {
      if (!/^\d{2}:\d{2}$/.test(lesson.start) || !/^\d{2}:\d{2}$/.test(lesson.end)) return;
      let eventDate = firstDate;
      if (eventDate === today && Number(lesson.start.slice(0, 2)) * 60 + Number(lesson.start.slice(3)) <= now.minutes) {
        eventDate = addDays(eventDate, 7);
      }
      if (eventDate > untilDate) return;
      let endDate = eventDate;
      if (lesson.end <= lesson.start) endDate = addDays(eventDate, 1);
      const description = [
        data.timetable,
        lesson.teacher && `Преподаватель: ${lesson.teacher}`,
        lesson.group && `Подгруппа: ${lesson.group}`,
        lesson.weeks && `Недели по EduPage: ${lesson.weeks}`
      ].filter(Boolean).join("\n");
      lines.push(...[
        "BEGIN:VEVENT",
        `UID:${encodeURIComponent(group.id)}-${dayIndex}-${lessonIndex}@tiue-schedule`,
        `DTSTAMP:${utcIcalDate(today, `${String(Math.floor(now.minutes / 60)).padStart(2, "0")}:${String(now.minutes % 60).padStart(2, "0")}`)}`,
        `DTSTART:${utcIcalDate(eventDate, lesson.start)}`,
        `DTEND:${utcIcalDate(endDate, lesson.end)}`,
        `RRULE:FREQ=WEEKLY;UNTIL:${utcIcalDate(untilDate, "23:59")}`,
        `SUMMARY:${escapeIcal(lesson.subject)}`,
        `DESCRIPTION:${escapeIcal(description)}`,
        lesson.room && `LOCATION:${escapeIcal(lesson.room)}`,
        "END:VEVENT"
      ].filter(Boolean));
    });
  });
  lines.push("END:VCALENDAR");
  const blob = new Blob([`${lines.join("\r\n")}\r\n`], {type: "text/calendar;charset=utf-8"});
  const link = document.createElement("a");
  const objectUrl = URL.createObjectURL(blob);
  link.href = objectUrl;
  link.download = `tiue-schedule-${group.id.replace(/[^a-zA-Z0-9_-]/g, "_")}.ics`;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

function applySchedule(payload, response, preferredGroupId) {
  const updatedData = validateSchedule(payload);
  if (!updatedData.groups.length) throw new Error("В расписании пока нет групп.");
  data = updatedData;

  const hadSchedule = Boolean(currentSchedule);
  groupSelect.replaceChildren();
  data.groups.forEach((group) => {
    const option = document.createElement("option");
    option.value = group.id;
    option.textContent = group.name;
    groupSelect.append(option);
  });

  const preferredGroupIds = Array.isArray(preferredGroupId) ? preferredGroupId : [preferredGroupId];
  const selected = data.groups.find((group) => preferredGroupIds.includes(group.id)) || data.groups[0];
  groupSelect.value = selected.id;
  currentSchedule = {
    ...selected,
    days: data.days,
    lessons: data.schedules[selected.id] || []
  };

  const todayIndex = data.days.findIndex((day, index) => weekdayIndex(day, index) === tashkentNow().weekday);
  if (!hadSchedule || currentDay >= data.days.length) currentDay = todayIndex >= 0 ? todayIndex : 0;
  versionLine.textContent = data.updated_at ? `Обновлено ${data.updated_at}` : "Время обновления неизвестно";
  versionLine.title = data.timetable || "";
  updateConnectionStatus(response.headers.get("X-Schedule-Offline") === "true");
  renderLessons();
  updateNextClass();
  lastScheduleRefresh = Date.now();
  try { localStorage.setItem("tiue-group", selected.id); } catch (error) { console.warn("Could not save selected group", error); }
}

async function refreshSchedule(preferredGroupId = groupSelect.value) {
  const response = await fetch("./schedule.json", {cache: "no-cache"});
  if (!response.ok) throw new Error(`schedule.json: HTTP ${response.status}`);
  applySchedule(await response.json(), response, preferredGroupId);
}

function reportRefreshError(error) {
  console.error("Could not refresh schedule", error);
  connectionStatus.textContent = "Не удалось обновить расписание. Показана последняя загруженная версия.";
  connectionStatus.hidden = false;
}

async function start() {
  try {
    const requested = new URLSearchParams(location.search).get("group_id");
    let saved;
    try { saved = localStorage.getItem("tiue-group"); } catch (error) { console.warn("Local storage is unavailable", error); }
    await refreshSchedule([requested, saved, groupSelect.value].filter(Boolean));

    groupSelect.addEventListener("change", () => {
      const group = data.groups.find((item) => item.id === groupSelect.value);
      currentSchedule = {...group, days: data.days, lessons: data.schedules[group.id] || []};
      try { localStorage.setItem("tiue-group", group.id); } catch (error) { console.warn("Could not save selected group", error); }
      renderLessons();
      updateNextClass();
    });
    searchInput.addEventListener("input", () => {
      if (searchInput.value.trim()) todayOnly = false;
      renderLessons();
    });
    todayButton.addEventListener("click", () => {
      currentDay = data.days.findIndex((day, index) => weekdayIndex(day, index) === tashkentNow().weekday);
      todayOnly = true;
      renderLessons();
    });
    document.querySelector("#calendar-button").addEventListener("click", downloadCalendar);
    setInterval(updateNextClass, 60_000);
    setInterval(() => refreshSchedule().catch(reportRefreshError), SCHEDULE_REFRESH_INTERVAL_MS);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && Date.now() - lastScheduleRefresh >= SCHEDULE_REFRESH_INTERVAL_MS) {
        refreshSchedule().catch(reportRefreshError);
      }
    });
  } catch (error) {
    showError(error);
  }
}

window.addEventListener("offline", () => updateConnectionStatus());
window.addEventListener("online", () => {
  updateConnectionStatus();
  location.reload();
});
window.addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  installPrompt = event;
  document.querySelector("#install-button").hidden = false;
});
document.querySelector("#install-button").addEventListener("click", async () => {
  if (!installPrompt) return;
  await installPrompt.prompt();
  await installPrompt.userChoice;
  installPrompt = null;
  document.querySelector("#install-button").hidden = true;
});

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("./service-worker.js").catch((error) => {
    console.error("Could not register offline support", error);
  });
}

start();
