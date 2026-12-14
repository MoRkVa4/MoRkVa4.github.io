const TIME_ZONE = "Asia/Tashkent";
const groupSelect = document.querySelector("#group-select");
const daysNav = document.querySelector("#days");
const lessonsSection = document.querySelector("#lessons");
const todayButton = document.querySelector("#today-button");
const connectionStatus = document.querySelector("#connection-status");
const versionLine = document.querySelector("#version");
const nextTitle = document.querySelector("#next-title");
const nextDetail = document.querySelector("#next-detail");
const SCHEDULE_REFRESH_INTERVAL_MS = 30 * 60 * 1000;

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
const weekdayShortNames = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"];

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
    button.setAttribute("aria-label", day);
    button.title = day;
    const fullLabel = document.createElement("span");
    fullLabel.className = "day-label-full";
    fullLabel.textContent = day;
    const compactLabel = document.createElement("span");
    compactLabel.className = "day-label-compact";
    compactLabel.textContent = weekdayShortNames[weekdayIndex(day, index)] || day.slice(0, 2);
    button.append(fullLabel, compactLabel);
    button.classList.toggle("active", !todayOnly && index === currentDay);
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

  const items = todayOnly && currentDay < 0 ? [] : currentSchedule.lessons[currentDay] || [];

  if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = todayOnly ? "На сегодня занятий по расписанию нет." : "На этот день занятий нет.";
    lessonsSection.append(empty);
    return;
  }

  items.forEach((lesson) => {
    const card = document.createElement("article");
    card.className = "lesson";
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
  const checkedAt = data.checked_at ? new Date(data.checked_at) : null;
  const checkedLabel = checkedAt && !Number.isNaN(checkedAt.getTime())
    ? new Intl.DateTimeFormat("ru-RU", {
      timeZone: TIME_ZONE,
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit"
    }).format(checkedAt)
    : null;
  versionLine.textContent = [
    data.updated_at ? `Расписание изменено ${data.updated_at}` : "Время изменения неизвестно",
    checkedLabel ? `источник проверен ${checkedLabel}` : null
  ].filter(Boolean).join(" · ");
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
    todayButton.addEventListener("click", () => {
      currentDay = data.days.findIndex((day, index) => weekdayIndex(day, index) === tashkentNow().weekday);
      todayOnly = true;
      renderLessons();
    });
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
