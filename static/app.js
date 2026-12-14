const PUSH_ENABLED = true;

const CLOCK_KEY = 'weather-assistant-clock';

function clockSetting() {
  return localStorage.getItem(CLOCK_KEY) === '12' ? '12' : '24';
}

function displayTime(text) {
  if (clockSetting() === '24') return text;
  const [hour, minute] = text.split(':');
  const halfOfDay = Number(hour) < 12 ? 'AM' : 'PM';
  const hourOnClockFace = Number(hour) % 12 || 12;
  if (minute === undefined) return `${hourOnClockFace} ${halfOfDay}`;
  return `${hourOnClockFace}:${minute} ${halfOfDay}`;
}

const els = {
  placeName: document.getElementById('place-name'),
  placeSun: document.getElementById('place-sun'),
  placeSelect: document.getElementById('place-select'),
  placeNote: document.getElementById('place-note'),
  backToSavedArea: document.getElementById('back-to-saved-area'),
  settingsSummary: document.getElementById('settings-summary'),
  forecast: document.getElementById('forecast'),
  week: document.getElementById('week'),
  weekDetails: document.getElementById('week-details'),
  weekTitle: document.getElementById('week-title'),
  weekBody: document.getElementById('week-body'),
  warnings: document.getElementById('warnings'),
  rain: document.getElementById('rain'),
  rainUpdated: document.getElementById('rain-updated'),
  rainTitle: document.getElementById('rain-title'),
  rainInfoToggle: document.getElementById('rain-info-toggle'),
  rainInfo: document.getElementById('rain-info'),
  rainLegend: document.getElementById('rain-legend'),
  rainBars: document.getElementById('rain-bars'),
  rainTicks: document.getElementById('rain-ticks'),
  status: document.getElementById('push-status'),
  button: document.getElementById('push-button'),
  pushSettings: document.getElementById('push-settings'),
  pushSummary: document.getElementById('push-summary'),
  pushToggle: document.getElementById('push-toggle'),
  iosHelp: document.getElementById('ios-help'),
  areaSelect: document.getElementById('area-select'),
  areaNote: document.getElementById('area-note'),
  testButton: document.getElementById('test-button'),
  sunsetLog: document.getElementById('sunset-log'),
  sunsetDate: document.getElementById('sunset-date'),
  sunsetSave: document.getElementById('sunset-save'),
  sunsetStatus: document.getElementById('sunset-status'),
  clockSelect: document.getElementById('clock-select'),
  rainAlerts: document.getElementById('rain-alerts'),
  rainAlertsToggle: document.getElementById('rain-alerts-toggle'),
  morningTime: document.getElementById('morning-time'),
  morningTimeSelect: document.getElementById('morning-time-select'),
  weekendMorning: document.getElementById('weekend-morning'),
  weekendMorningToggle: document.getElementById('weekend-morning-toggle'),
  themeToggle: document.getElementById('theme-toggle'),
  themeMenu: document.getElementById('theme-menu'),
  inApp: document.getElementById('in-app'),
  inAppText: document.getElementById('in-app-text'),
  inAppOpen: document.getElementById('in-app-open'),
  inAppCopy: document.getElementById('in-app-copy'),
  inAppNote: document.getElementById('in-app-note'),
  aboutToggle: document.getElementById('about-toggle'),
  about: document.getElementById('about'),
  changelog: document.getElementById('changelog'),
  changelogEntries: document.getElementById('changelog-entries'),
};

let registration = null;
let selectedArea = null;
let isAdminUser = false;

// if not subscribed, enables us to keep users location in browser
const AREA_KEY = 'weather-assistant-area';

function rememberedArea() {
  try {
    const stored = localStorage.getItem(AREA_KEY);
    return stored === null ? null : Number(stored);
  } catch (err) {
    return null;
  }
}

function rememberArea(areaId) {
  try {
    localStorage.setItem(AREA_KEY, String(areaId));
  } catch (err) {
  }
}

async function setUpAreas() {
  const res = await fetch('/api/areas');
  if (!res.ok) return;
  const { areas, default: defaultArea } = await res.json();

  const remembered = rememberedArea();
  selectedArea = remembered === null ? defaultArea : remembered;
  if (!areas.some((a) => a.id === selectedArea)) selectedArea = defaultArea;

  const groups = new Map();
  for (const a of areas) {
    if (!groups.has(a.group)) {
      const group = document.createElement('optgroup');
      group.label = a.group;
      groups.set(a.group, group);
    }
    const option = document.createElement('option');
    option.value = a.id;
    option.textContent = a.name;
    option.selected = a.id === selectedArea;
    groups.get(a.group).append(option);
  }
  els.areaSelect.replaceChildren(...groups.values());
  els.areaSelect.onchange = () => changeArea(Number(els.areaSelect.value));

  const locateOption = document.createElement('option');
  locateOption.value = 'locate';
  locateOption.textContent = '📍 Use my location';
  els.placeSelect.replaceChildren(locateOption, ...els.areaSelect.cloneNode(true).children);
  els.placeSelect.value = selectedArea;
  els.placeSelect.onchange = () => {
    if (els.placeSelect.value === 'locate') {
      // back to the current place so picking "use my location" again still fires
      els.placeSelect.value = selectedArea;
      locateMe(viewAreaTemporarily, els.placeNote);
    } else {
      viewAreaTemporarily(Number(els.placeSelect.value));
    }
  };
  els.backToSavedArea.onclick = () => viewAreaTemporarily(Number(els.areaSelect.value));
  updateSettingsSummary();
}

async function viewAreaTemporarily(areaId) {
  selectedArea = areaId;
  els.placeNote.textContent = '';
  els.backToSavedArea.textContent = `Back to ${els.areaSelect.selectedOptions[0].textContent}`;
  els.backToSavedArea.hidden = areaId === Number(els.areaSelect.value);
  await loadForecast();
  await loadNearTermForecast();
}


async function loadWarnings() {
  try {
    const params = new URLSearchParams({ day: forecastDay, clock: clockSetting() });
    if (selectedArea !== null) params.set('area', selectedArea);
    const res = await fetch(`/api/warnings?${params}`);
    if (!res.ok) throw new Error(`server said ${res.status}`);
    const { warnings } = await res.json();
    // only the titles, each opens to its time and text
    els.warnings.replaceChildren(...warnings.map(({ name, icon, when, instruction, color }) => {
      const warning = document.createElement('details');
      warning.className = 'warning';
      const summary = document.createElement('summary');
      const img = document.createElement('img');
      img.src = icon;
      img.alt = '';
      img.className = 'warning-icon';
      // bold only for orange and red
      const title = document.createElement(color === 'yellow' ? 'span' : 'strong');
      title.textContent = name;
      summary.append(img, title);
      const time = document.createElement('p');
      time.className = 'muted';
      time.textContent = when;
      const advice = [];
      let list = null;
      for (const { title: heading, text } of instruction) {
        if (heading) {
          if (!list) {
            list = document.createElement('ul');
            list.className = 'warning-advice';
            advice.push(list);
          }
          const item = document.createElement('li');
          const bold = document.createElement('strong');
          bold.textContent = `${heading}: `;
          item.append(bold, text);
          list.append(item);
        } else {
          list = null;
          const paragraph = document.createElement('p');
          paragraph.textContent = text;
          advice.push(paragraph);
        }
      }
      warning.append(summary, time, ...advice);
      return warning;
    }));
    els.warnings.dataset.level = ['red', 'orange', 'yellow'].find((level) => warnings.some(({ color }) => color === level)) || '';
    els.warnings.hidden = warnings.length === 0;
  } catch (err) {
    els.warnings.hidden = true;
  }
}

async function changeArea(areaId) {
  selectedArea = areaId;
  rememberArea(areaId);
  els.areaSelect.value = areaId;
  els.areaNote.textContent = '';
  els.placeNote.textContent = '';
  els.backToSavedArea.hidden = true;
  await loadForecast();
  await loadNearTermForecast();

  if (!registration) return;
  const subscription = await registration.pushManager.getSubscription();
  if (!subscription) return;

  try {
    const res = await fetch('/api/area', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint, area: areaId }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
    const { area_name: areaName, temporary } = await res.json();
    els.areaNote.textContent = temporary
      ? `Notifications now follow ${areaName}. We'll send you one when it's fully supported.`
      : `Notifications now follow ${areaName}.`;
  } catch (err) {
    els.areaNote.textContent = `Could not move your notifications: ${err.message}`;
  }
}

function periodTiles(now, temperatures) {
  const wrapper = document.createElement('div');
  const tiles = document.createElement('div');
  tiles.className = 'period-tiles';
  const hoursPanel = document.createElement('div');
  hoursPanel.className = 'period-hours';
  hoursPanel.hidden = true;

  if (now && now.temperature !== null) {
    const caption = now.feels_like === null ? '' : `feels like ${now.feels_like}°`;
    tiles.append(periodTile('Now', now.icon, `${now.temperature}°`, caption));
  }

  for (const period of Object.values(temperatures || {})) {
    const value = period.temperature === null ? 'no data' : `${period.temperature}°`;
    const tile = periodTile(period.label, period.icon, value, '');
    if (period.wind) {
      const wind = document.createElement('span');
      wind.className = 'period-tile-wind';
      wind.dataset.strength = period.wind.strength;
      appendWindReading(wind, period.wind);
      tile.append(wind);
    }
    if (period.hours && period.hours.length) {
      tile.setAttribute('aria-expanded', 'false');
      tile.onclick = () => {
        const opening = tile.getAttribute('aria-expanded') === 'false';
        for (const other of tiles.querySelectorAll('[aria-expanded]')) other.setAttribute('aria-expanded', 'false');
        tile.setAttribute('aria-expanded', String(opening));
        const hours = period.hours.map((hour) => ({ ...hour, label: displayTime(hour.label) }));
        if (isAdminUser) {
          hoursPanel.replaceChildren(weatherHourBoxes(hours));
        } else {
          hoursPanel.replaceChildren(hourStrip(hours));
        }
        hoursPanel.hidden = !opening;
      };
    }
    tiles.append(tile);
  }

  const count = tiles.children.length;
  tiles.style.setProperty('--tile-columns', count === 4 ? 2 : Math.min(count, 3));
  wrapper.append(tiles, hoursPanel);
  return wrapper;
}

function periodTile(label, icon, value, caption) {
  const tile = document.createElement(label === 'Now' ? 'div' : 'button');
  tile.className = 'period-tile';
  if (tile.tagName === 'BUTTON') tile.type = 'button';

  const name = document.createElement('span');
  name.className = 'period-tile-label';
  name.textContent = label;
  tile.append(name);

  const reading = document.createElement('span');
  reading.className = 'period-tile-value';
  if (icon) {
    const img = document.createElement('img');
    img.src = icon;
    img.alt = '';
    reading.append(img);
  }
  reading.append(value);

  // beside the temperature, so the tile doesn't grow taller than the others
  if (caption) {
    const note = document.createElement('span');
    note.className = 'period-tile-caption';
    note.textContent = caption;
    reading.append(note);
  }
  tile.append(reading);
  return tile;
}

function hourStrip(hours) {
  const strip = document.createElement('ol');
  strip.className = 'temp-hours';
  for (const { label, temperature, icon, low } of hours) {
    const item = document.createElement('li');
    const time = document.createElement('span');
    time.className = 'temp-hour';
    time.textContent = label;
    const value = document.createElement('span');
    value.textContent = temperature === null ? '–' : `${temperature}°`;
    item.append(time);
    if (icon) {
      const img = document.createElement('img');
      img.src = icon;
      img.alt = '';
      img.width = 28;
      img.height = 28;
      item.append(img);
    }
    item.append(value);
    if (low !== undefined && low !== null) {
      const night = document.createElement('span');
      night.className = 'temp-low';
      night.textContent = `${low}°`;
      item.append(night);
    }
    strip.append(item);
  }
  return strip;
}

function weatherHourBoxes(hours) {
  const panel = document.createElement('div');
  panel.className = 'hour-panel';
  const columns = hours.length > 6 ? Math.ceil(hours.length / 2) : hours.length;
  panel.style.setProperty('--columns', columns);
  const windLine = hours.some((hour) => hour.weather.wind);
  const amountLine = hours.some((hour) => hour.weather.amount);

  hours.forEach((hour, column) => {
    const { weather } = hour;
    const box = document.createElement('div');
    box.className = 'hour-box';
    box.style.setProperty('--col', column % columns);
    if (weather.night) box.classList.add('night');
    if (weather.precipitation) box.classList.add(weather.precipitation);
    if (weather.unsure) box.classList.add('unsure');
    if (weather.sky && !weather.precipitation) box.classList.add(weather.sky);
    if (weather.night && !weather.sky && !weather.precipitation) box.classList.add('cloudy');

    const time = document.createElement('span');
    time.className = 'hour-label';
    time.textContent = hour.label;
    const value = document.createElement('span');
    value.textContent = hour.temperature === null ? '–' : `${hour.temperature}°`;
    box.append(time, value);

    if (amountLine) {
      const amount = document.createElement('span');
      amount.className = 'hour-amount';
      amount.textContent = weather.amount || '';
      box.append(amount);
    }

    if (windLine) {
      const wind = document.createElement('span');
      wind.className = 'hour-wind';
      if (weather.wind) {
        wind.dataset.strength = weather.wind.strength;
        appendWindReading(wind, weather.wind);
      }
      box.append(wind);
    }
    panel.append(box);
  });

  const wrapper = document.createElement('div');
  wrapper.append(panel);
  if (hours.some((hour) => hour.weather.unsure)) {
    const note = document.createElement('p');
    note.className = 'muted hour-note';
    note.textContent = 'Frosted: may stay dry';
    wrapper.append(note);
  }
  return wrapper;
}

function windArrow(degrees) {
  const arrow = document.createElement('span');
  arrow.className = 'wind-direction';
  arrow.style.transform = `rotate(${degrees}deg)`;
  arrow.innerHTML = '<svg viewBox="0 0 12 12" width="12" height="12" aria-hidden="true"><path d="M6 1v9M2.5 6.5 6 10l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  return arrow;
}

// arrow, then speed(gust), with strong gusts in bold
function appendWindReading(element, wind) {
  if (wind.degrees !== null) element.append(windArrow(wind.degrees));
  element.append(`${wind.speed}`);
  if (wind.gust !== null) {
    const gust = document.createElement(wind.strong_gust ? 'strong' : 'span');
    gust.textContent = `(${wind.gust})`;
    element.append(gust);
  }
}

function windStrip(groups) {
  const strip = document.createElement('ol');
  strip.className = 'temp-hours wind-hours';
  for (const { hours, degrees, speed, gust, strength } of groups) {
    const item = document.createElement('li');
    item.dataset.strength = strength;
    const time = document.createElement('span');
    time.className = 'temp-hour';
    time.textContent = hours;
    const value = document.createElement('span');
    if (degrees !== null) value.append(windArrow(degrees));
    value.append(gust === null ? `${speed}` : `${speed}(${gust})`);
    item.append(time, value);
    strip.append(item);
  }
  return strip;
}

function conditionList(items) {
  const list = document.createElement('ul');
  list.className = 'conditions';

  for (const item of items || []) {
    const row = document.createElement('li');
    row.dataset.kind = item.kind;

    const mark = document.createElement('span');
    mark.className = 'condition-mark';
    if (item.icon) {
      const icon = document.createElement('img');
      icon.src = item.icon;
      icon.alt = '';
      mark.append(icon);
    } else {
      mark.textContent = item.emoji;
    }

    const text = document.createElement('span');
    for (const part of item.text.split(/([↓↙←↖↑↗→↘])/)) {
      if (part && '↓↙←↖↑↗→↘'.includes(part)) {
        const arrow = document.createElement('span');
        arrow.className = 'wind-arrow';
        arrow.textContent = part;
        text.append(arrow);
      } else {
        text.append(part);
      }
    }

    if (item.details.length) {
      const details = document.createElement('details');
      details.className = 'condition-details';
      const summary = document.createElement('summary');
      const toggle = document.createElement('span');
      toggle.className = 'details-toggle';
      toggle.textContent = 'Detailed';
      summary.append(mark, text, toggle);
      if (item.kind === 'wind') {
        details.append(summary, windStrip(item.details));
      } else {
        const lines = document.createElement('ul');
        for (const line of item.details) {
          const lineItem = document.createElement('li');
          const icon = document.createElement('img');
          icon.src = line.icon;
          icon.alt = line.label;
          icon.title = line.label;
          icon.width = 34;
          icon.height = 34;
          lineItem.append(icon, `${line.hours} · ${line.amount}`);
          lines.append(lineItem);
        }
        details.append(summary, lines);
      }
      row.append(details);
    } else {
      row.append(mark, text);
    }
    list.append(row);
  }
  return list;
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

function shortDate(isoDay) {
  const [, month, day] = isoDay.split('-').map(Number);
  return `${day} ${MONTHS[month - 1]}`;
}

let forecastDay = 'today';
let forecastLoadedAt = 0;

async function loadForecast(day = 'today') {
  els.forecast.setAttribute('aria-busy', 'true');
  try {
    const params = new URLSearchParams({ clock: clockSetting() });
    if (selectedArea !== null) params.set('area', selectedArea);
    if (day === 'tomorrow') params.set('day', 'tomorrow');
    const res = await fetch(`/api/forecast?${params}`);
    if (!res.ok) throw new Error(`server said ${res.status}`);
    const data = await res.json();
    if (data.sky_colours) document.body.dataset.skyColours = data.sky_colours;
    forecastDay = day;

    const [sunrise, sunset] = [['🌅', data.sunrise], ['🌇', data.sunset]].map(([emoji, hour]) => {
      const icon = document.createElement('span');
      icon.className = 'place-icon';
      icon.textContent = emoji;
      const span = document.createElement('span');
      span.className = 'nowrap';
      span.append(icon, ` ${displayTime(hour)}`);
      return span;
    });
    els.placeName.textContent = data.area;
    els.placeSun.replaceChildren(' ', sunrise, ' ', sunset);
    els.placeSelect.value = selectedArea;

    const dayLabel = shortDate(data.day);
    const heading = document.createElement('p');
    heading.className = 'forecast-day';
    heading.textContent = dayLabel;
    if (data.updated_at) {
      const updated = document.createElement('span');
      updated.className = 'muted updated-note';
      updated.textContent = `updated ${displayTime(data.updated_at)}`;
      heading.append(updated);
    }

    const headingRow = document.createElement('div');
    headingRow.className = 'forecast-day-row';
    headingRow.append(heading);

    if (day === 'today') {
      headingRow.append(dayFlipButton('Tomorrow ›', 'tomorrow'));
    } else if (day === 'tomorrow') {
      headingRow.append(dayFlipButton('‹ Today', 'today'));
    }

    els.forecast.classList.remove('page-flip');
    void els.forecast.offsetWidth;
    els.forecast.replaceChildren(
      headingRow,
      periodTiles(data.now, data.temperatures),
      conditionList(data.conditions),
    );

    els.week.hidden = !(data.week && data.week.length);
    if (data.week && data.week.length) {
      els.weekTitle.textContent = `Next ${data.week.length} days`;
      els.weekBody.replaceChildren(hourStrip(data.week), conditionList(data.week_summary));
    }
    els.forecast.classList.add('page-flip');
    if (day === 'today') showPhoto();
    loadWarnings();
    forecastLoadedAt = Date.now();
  } catch (err) {
    els.placeName.textContent = '';
    els.placeSun.textContent = '';
    els.forecast.textContent = `Could not load the forecast (${err.message}).`;
  } finally {
    els.forecast.setAttribute('aria-busy', 'false');
  }
}

const PHOTO_REFRESH_MS = 20 * 60 * 1000;
let photoArea;
let photoName = null;
let photoPickedAt = 0;

let photoVideo = null;

function showPhotoDetails({ description, credit, accent, accent_dark: accentDark }) {
  const body = document.body;
  body.toggleAttribute('data-photo-accent', Boolean(accent));
  body.toggleAttribute('data-photo-accent-dark', Boolean(accentDark));
  if (accent) {
    body.style.setProperty('--photo-from', accent[0]);
    body.style.setProperty('--photo-to', accent[1]);
  }
  if (accentDark) {
    body.style.setProperty('--photo-dark-from', accentDark[0]);
    body.style.setProperty('--photo-dark-to', accentDark[1]);
  }
  const caption = [description, credit && `Photo: ${credit}`].filter(Boolean).join(' · ');
  const captionLine = document.getElementById('photo-caption');
  captionLine.textContent = caption;
  captionLine.hidden = !caption;
  const footerLine = document.getElementById('photo-description');
  footerLine.textContent = description ? `Photo: ${description}` : '';
  footerLine.hidden = !description;
}
const backgroundVideo = document.createElement('video');
backgroundVideo.className = 'background-video';
backgroundVideo.muted = true;
backgroundVideo.loop = true;
backgroundVideo.playsInline = true;
backgroundVideo.preload = 'none';
backgroundVideo.setAttribute('aria-hidden', 'true');
backgroundVideo.addEventListener('playing', () => backgroundVideo.classList.add('playing'));
document.body.prepend(backgroundVideo);

// no videos for lowdata mode, reduced motion, low power
function showVideo(link) {
  backgroundVideo.classList.remove('playing');
  backgroundVideo.removeAttribute('src');
  backgroundVideo.load();
  const saveData = Boolean(navigator.connection && navigator.connection.saveData);
  const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (!link || saveData || reducedMotion) return;
  backgroundVideo.src = link;
  backgroundVideo.play().catch(() => { });
}

async function showPhoto(comingBack = false) {
  if (!document.body.classList.contains('photo-mode')) return;
  const areaId = selectedArea ?? rememberedArea();
  const pickedLongAgo = Date.now() - photoPickedAt > PHOTO_REFRESH_MS;
  if (areaId === photoArea && !(comingBack && pickedLongAgo)) return;
  photoArea = areaId;
  photoPickedAt = Date.now();
  try {
    // keep the current photo if it still fits
    const params = new URLSearchParams();
    if (areaId !== null) params.set('area', areaId);
    if (photoName) params.set('current', photoName);
    const res = await fetch(`/api/background?${params}`);
    const details = await res.json();
    const { area, name, link, video } = details;
    photoArea = area;
    if (name === photoName && link) return;
    photoName = name;
    photoVideo = video;
    showPhotoDetails(details);
    if (!link) {
      document.body.style.setProperty('--photo', 'none');
      showVideo(null);
      return;
    }
    // shown once downloaded
    const image = new Image();
    image.onload = image.onerror = () => {
      document.body.style.setProperty('--photo', `url("${link}")`);
      showVideo(video);
    };
    image.src = link;
  } catch (err) {
    photoArea = undefined;
  }
}

function dayFlipButton(label, targetDay) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'day-flip';
  button.textContent = label;
  button.onclick = () => loadForecast(targetDay);
  return button;
}

let swipeStart = null;
els.forecast.addEventListener('touchstart', (event) => {
  swipeStart = event.touches.length === 1 ? event.touches[0] : null;
}, { passive: true });
els.forecast.addEventListener('touchend', (event) => {
  if (!swipeStart) return;
  const end = event.changedTouches[0];
  const sideways = end.clientX - swipeStart.clientX;
  const upDown = end.clientY - swipeStart.clientY;
  swipeStart = null;
  if (Math.abs(sideways) < 60 || Math.abs(sideways) < 2 * Math.abs(upDown)) return;
  if (sideways < 0 && forecastDay === 'today') loadForecast('tomorrow');
  if (sideways > 0 && forecastDay === 'tomorrow') loadForecast('today');
});

const POLLING_REGION_TIME_ZONE = 'Europe/Oslo';
const ACTIVE_POLL_MS = 10 * 60 * 1000;
const SLEEP_CHECK_MS = 60 * 60 * 1000;

const QUIET_HOURS_START = 23;
const QUIET_HOURS_END = 6;

function inQuietHours(hour) {
  return hour >= QUIET_HOURS_START || hour < QUIET_HOURS_END;
}

function pollingRegionHour() {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: POLLING_REGION_TIME_ZONE,
    hour: '2-digit',
    hour12: false,
  }).formatToParts(new Date());
  return Number(parts.find((part) => part.type === 'hour').value);
}

function nextNearTermForecastPoll() {
  return inQuietHours(pollingRegionHour()) ? SLEEP_CHECK_MS : ACTIVE_POLL_MS;
}

let nearTermLoadedAt = 0;

async function loadNearTermForecast() {
  try {
    const url = selectedArea === null
      ? '/api/near-term-forecast'
      : `/api/near-term-forecast?area=${selectedArea}`;
    const res = await fetch(url);
    if (!res.ok) throw new Error(`server said ${res.status}`);
    const data = await res.json();
    nearTermLoadedAt = Date.now();
    if (!data.available) {
      els.rain.hidden = true;
      return;
    }
    els.rainTitle.textContent = `Two-hour ${data.kind || 'precipitation'}`;
    renderRainStrip(data);
    els.rain.hidden = false;
  } catch (err) {
    els.rain.hidden = true;
  }
}

const STALE_AFTER_MS = 15 * 60 * 1000;
const TEMPORARY_AREA_MS = 30 * 60 * 1000;
let hiddenAt = 0;

function refreshIfStale() {
  if (document.visibilityState === 'hidden') hiddenAt = Date.now();
  if (document.visibilityState !== 'visible') return;
  const now = Date.now();
  // back to showing the saved place after being away
  const showingTemporaryArea = !els.backToSavedArea.hidden;
  if (showingTemporaryArea && now - hiddenAt > TEMPORARY_AREA_MS) {
    selectedArea = Number(els.areaSelect.value);
    els.backToSavedArea.hidden = true;
    els.placeNote.textContent = '';
  }
  showPhoto(true);
  if (now - forecastLoadedAt > STALE_AFTER_MS) {
    loadForecast(forecastDay);
    // also records last_seen for push subscribers
    if (registration) showSubscriptionOptions();
  }
  if (now - nearTermLoadedAt > STALE_AFTER_MS) loadNearTermForecast();
}

document.addEventListener('visibilitychange', refreshIfStale);
window.addEventListener('pageshow', (event) => {
  if (event.persisted) refreshIfStale();
});

function scheduleNearTermForecastPoll() {
  setTimeout(async () => {
    if (!inQuietHours(pollingRegionHour())) await loadNearTermForecast();
    scheduleNearTermForecastPoll();
  }, nextNearTermForecastPoll());
}

// tapping the graph explains the bars for a moment, instead of a permanent caption
els.rainInfoToggle.onclick = () => {
  els.rainInfo.hidden = !els.rainInfo.hidden;
  els.rainInfoToggle.setAttribute('aria-expanded', String(!els.rainInfo.hidden));
};

function renderRainStrip(data) {
  els.rainUpdated.textContent = `updated ${displayTime(data.updated_at)}`;
  els.rainLegend.replaceChildren(...data.legend.map(({ level, text }) => {
    const item = document.createElement('li');
    const swatch = document.createElement('span');
    swatch.className = `rain-swatch rain-${level}`;
    item.append(swatch, text);
    return item;
  }));
  const scale = Math.max(data.peak_rate, data.scale_floor);

  els.rainBars.replaceChildren(
    ...data.steps.map((step) => {
      const bar = document.createElement('div');
      bar.className = `rain-bar rain-${step.level}`;
      if (step.level !== 'dry') {
        const share = Math.min(step.rate / scale, 1) * 100;
        bar.style.height = `max(3px, ${share}%)`;
      }
      bar.title = `${displayTime(step.time)} · ${step.rate.toFixed(1)} mm/h`;
      return bar;
    })
  );

  els.rainTicks.replaceChildren(
    ...data.steps.map((step, index) => {
      const cell = document.createElement('div');
      cell.className = 'rain-tick';
      const [hour, minute] = step.time.split(':');
      const roundTime = Number(minute) % 30 < 5;
      const roomForLabel = index >= 3 && index <= data.steps.length - 3;
      if (index === 0 || (roundTime && roomForLabel)) {
        const label = document.createElement('span');
        label.textContent = displayTime(index === 0 ? step.time : `${hour}:${Number(minute) < 30 ? '00' : '30'}`);
        cell.append(label);
      }
      return cell;
    })
  );
}

function isIOS() {
  return /iP(hone|ad|od)/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
}

const SHARE_ICON = '<svg class="inline-icon" viewBox="0 0 24 24" aria-hidden="true">'
  + '<path d="M12 3v12M8 7l4-4 4 4M8 11H6a1 1 0 0 0-1 1v8a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-8a1 1 0 0 0-1-1h-2"/></svg>';
const SHARE = `${SHARE_ICON} <strong>Share</strong>`;

function shareStepHtml() {
  const ua = navigator.userAgent;
  if (/CriOS/.test(ua)) return `Tap ${SHARE} at the top right, in the address bar`;
  if (/FxiOS|EdgiOS/.test(ua)) return `Open the browser menu and tap ${SHARE}`;
  if (/iPad/.test(ua) || navigator.platform === 'MacIntel') {
    return `Tap ${SHARE} at the top right of the screen`;
  }
  return `Tap ${SHARE} at the bottom of the screen. Don't see it? Tap `
    + '<span class="key">•••</span> next to the address bar first';
}


function inAppBrowser() {
  const ua = navigator.userAgent;
  if (/Instagram/.test(ua)) return 'Instagram';
  if (/MessengerForiOS|Orca-Android/.test(ua)) return 'Messenger';
  if (/FBAN|FBAV|FB_IAB/.test(ua)) return 'Facebook';
  if (/LinkedInApp/.test(ua)) return 'LinkedIn';
  if (/Snapchat/.test(ua)) return 'Snapchat';
  if (/Telegram/.test(ua) || window.TelegramWebviewProxy || window.TelegramWebview) return 'Telegram';
  return null;
}

function isAndroid() {
  return /Android/.test(navigator.userAgent);
}


// Undocumented schemes that hand the page to the real browser; they work in some
// apps and not others (Meta's are unreliable), so the menu route stays primary.
function escapeUrl() {
  const { host, pathname, search } = window.location;
  if (isIOS()) return `x-safari-https://${host}${pathname}${search}`;
  if (isAndroid()) {
    return `intent://${host}${pathname}${search}#Intent;scheme=https;package=com.android.chrome;end`;
  }
  return null;
}

async function copyLink() {
  const url = window.location.href;
  try {
    await navigator.clipboard.writeText(url);
    els.inAppNote.textContent =
      `Copied. Open your browser, paste it into the address bar and enjoy!`;
  } catch (err) {
    els.inAppNote.textContent = `Copy this link and open it in the browser: ${url}`;
  }
}

function showInAppBanner() {
  const app = inAppBrowser();
  if (!app) return;

  els.inAppText.innerHTML = `Weather Asst. is best enjoyed in a full browser. `
    + 'Tap <span class="key">•••</span> at the top, then '
    + '<strong>Open in (browser)</strong>';

  const url = escapeUrl();
  if (url) {
    els.inAppOpen.textContent = `Open in browser`;
    els.inAppOpen.onclick = () => {
      els.inAppNote.textContent = 'If nothing happens, use the ••• menu or Copy link.';
      window.location.href = url;
    };
    els.inAppOpen.hidden = false;
  }
  els.inAppCopy.onclick = copyLink;
  els.inApp.hidden = false;
}

function isInstalled() {
  return window.navigator.standalone === true ||
    window.matchMedia('(display-mode: standalone)').matches;
}

function urlBase64ToUint8Array(base64url) {
  const padding = '='.repeat((4 - (base64url.length % 4)) % 4);
  const base64 = (base64url + padding).replace(/-/g, '+').replace(/_/g, '/');
  const raw = atob(base64);
  return Uint8Array.from([...raw].map((c) => c.charCodeAt(0)));
}

function setButton(label, handler, secondary = false) {
  els.button.textContent = label;
  els.button.hidden = false;
  els.button.disabled = false;
  els.button.classList.toggle('secondary', secondary);
  els.button.onclick = handler;
}

async function setUpPush() {
  if (!PUSH_ENABLED) {
    els.status.textContent =
      'Coming soon — a morning forecast and a notification if sun pops up. ' +
      'For now, @WhisperWeatherBot on Telegram does this.';
    return;
  }

  if (inAppBrowser()) {
    els.status.textContent =
      'Notifications need your normal browser. See the box at the top of the page.';
    return;
  }

  if (!('serviceWorker' in navigator) || !('PushManager' in window)) {
    if (isIOS() && !isInstalled()) {
      els.status.textContent = 'Almost there..';
      document.getElementById('ios-share-step').innerHTML = shareStepHtml();
      els.iosHelp.hidden = false;
    } else {
      els.status.textContent = 'This browser does not support push notifications.';
    }
    return;
  }

  registration = await navigator.serviceWorker.register('/sw.js');

  if (Notification.permission === 'denied') {
    els.status.textContent =
      'Notifications are blocked for this site. Re-allow them in your browser settings, then reload.';
    return;
  }

  const existing = await registration.pushManager.getSubscription();
  existing ? showSubscribed() : showUnsubscribed();
}

function showSubscribed() {
  els.status.hidden = true;
  els.button.hidden = true;
  els.pushToggle.checked = true;
  els.pushToggle.onchange = () => {
    if (!els.pushToggle.checked) unsubscribe();
  };
  updatePushSummary();
  els.pushSettings.hidden = false;
  updateSettingsSummary();
  showSubscriptionOptions();
}

function updatePushSummary() {
  const parts = ['🔔 On'];
  if (!els.morningTime.hidden) {
    const days = els.weekendMorningToggle.checked ? 'every day' : 'on weekdays';
    parts.push(`${els.morningTimeSelect.value} ${days}`);
  }
  if (!els.rainAlerts.hidden && els.rainAlertsToggle.checked) parts.push('rain alerts');
  els.pushSummary.replaceChildren(...parts.flatMap((part, index) => {
    const span = document.createElement('span');
    span.className = 'summary-part';
    span.textContent = part;
    return index === 0 ? [span] : [' · ', span];
  }));
}

function showUnsubscribed() {
  els.status.hidden = false;
  els.status.textContent = 'Off — turn them on for a morning forecast and sun updates.';
  setButton('Enable notifications', subscribe);
  els.pushSettings.hidden = true;
  els.pushSettings.open = false;
  els.testButton.hidden = true;
  els.sunsetLog.hidden = true;
  els.rainAlerts.hidden = true;
  els.morningTime.hidden = true;
  els.weekendMorning.hidden = true;
  updateSettingsSummary();
}

function renderRainAlerts(enabled) {
  els.rainAlertsToggle.checked = enabled;
  els.rainAlertsToggle.onchange = () => saveRainAlerts(els.rainAlertsToggle.checked);
  els.rainAlerts.hidden = false;
}

async function showSubscriptionOptions() {
  try {
    const subscription = await registration.pushManager.getSubscription();
    if (!subscription) return;

    const res = await fetch('/api/me', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint }),
    });
    if (!res.ok) return;

    const {
      is_admin: isAdmin,
      rain_alerts: rainAlerts,
      morning_push_at: morningPushAt,
      morning_push_options: morningPushOptions,
      weekend_morning_push: weekendMorningPush,
    } = await res.json();

    renderRainAlerts(rainAlerts);
    renderMorningTime(morningPushAt, morningPushOptions);
    renderWeekendMorning(weekendMorningPush);
    updatePushSummary();

    isAdminUser = isAdmin;
    document.body.classList.toggle('admin-user', isAdmin);
    if (!isAdmin) return;
    els.testButton.hidden = false;
    els.testButton.disabled = false;
    els.testButton.textContent = 'Send a test notification';
    els.testButton.onclick = sendTestPush;
    showSunsetLog();
  } catch (err) {
    console.warn('Could not check subscription options:', err);
  }
}

function renderMorningTime(selected, options) {
  els.morningTimeSelect.replaceChildren(
    ...options.map((value) => new Option(displayTime(value), value, false, value === selected))
  );
  els.morningTimeSelect.onchange = () => saveMorningTime(els.morningTimeSelect.value, selected);
  els.morningTime.hidden = false;
}

async function saveMorningTime(time, previous) {
  els.morningTimeSelect.disabled = true;
  try {
    const subscription = await registration.pushManager.getSubscription();
    const res = await fetch('/api/morning-time', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint, time }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
    els.morningTimeSelect.onchange = () => saveMorningTime(els.morningTimeSelect.value, time);
  } catch (err) {
    els.morningTimeSelect.value = previous;
    els.areaNote.textContent = `Could not save that: ${err.message}`;
  } finally {
    els.morningTimeSelect.disabled = false;
    updatePushSummary();
  }
}

function renderWeekendMorning(enabled) {
  els.weekendMorningToggle.checked = enabled;
  els.weekendMorningToggle.onchange = () => saveWeekendMorning(els.weekendMorningToggle.checked);
  els.weekendMorning.hidden = false;
}

async function saveWeekendMorning(enabled) {
  els.weekendMorningToggle.disabled = true;
  try {
    const subscription = await registration.pushManager.getSubscription();
    const res = await fetch('/api/weekend-morning', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint, enabled }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
  } catch (err) {
    els.weekendMorningToggle.checked = !enabled;
    els.areaNote.textContent = `Could not save that: ${err.message}`;
  } finally {
    els.weekendMorningToggle.disabled = false;
    updatePushSummary();
  }
}

async function saveRainAlerts(enabled) {
  els.rainAlertsToggle.disabled = true;
  try {
    const subscription = await registration.pushManager.getSubscription();
    const res = await fetch('/api/rain-alerts', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint, enabled }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
  } catch (err) {
    els.rainAlertsToggle.checked = !enabled;
    els.areaNote.textContent = `Could not save that: ${err.message}`;
  } finally {
    els.rainAlertsToggle.disabled = false;
    updatePushSummary();
  }
}

function showSunsetLog() {
  const today = new Date().toLocaleDateString('sv-SE');
  els.sunsetDate.value = today;
  els.sunsetDate.max = today;
  els.sunsetLog.onchange = () => {
    els.sunsetSave.disabled = !els.sunsetLog.querySelector('input[name="sunset-rating"]:checked');
  };
  els.sunsetSave.onclick = saveSunsetRating;
  els.sunsetLog.hidden = false;
}

async function saveSunsetRating() {
  const rating = els.sunsetLog.querySelector('input[name="sunset-rating"]:checked').value;
  els.sunsetSave.disabled = true;
  els.sunsetStatus.textContent = 'Saving…';
  try {
    const subscription = await registration.pushManager.getSubscription();
    const res = await fetch('/api/sunset-rating', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint, for_date: els.sunsetDate.value, rating }),
    });
    if (!res.ok) {
      const { detail } = await res.json().catch(() => ({}));
      throw new Error(typeof detail === 'string' ? detail : `server said ${res.status}`);
    }
    els.sunsetStatus.textContent = 'Saved';
  } catch (err) {
    els.sunsetStatus.textContent = `Not saved: ${err.message}`;
  } finally {
    els.sunsetSave.disabled = false;
  }
}

async function sendTestPush() {
  els.testButton.disabled = true;
  els.testButton.textContent = 'Sending…';
  try {
    const subscription = await registration.pushManager.getSubscription();
    const res = await fetch('/api/test-push', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ endpoint: subscription.endpoint }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
    els.testButton.textContent = 'Sent';
  } catch (err) {
    els.testButton.textContent = `Failed: ${err.message}`;
  } finally {
    setTimeout(() => {
      els.testButton.disabled = false;
      els.testButton.textContent = 'Send a test notification';
    }, 4000);
  }
}

async function subscribe() {
  els.button.disabled = true;
  els.status.textContent = 'Waiting for permission…';
  try {
    const permission = await Notification.requestPermission();
    if (permission !== 'granted') {
      els.status.textContent = permission === 'denied'
        ? 'Notifications blocked. You can re-allow them in your browser settings.'
        : 'Permission dismissed — tap the button to try again.';
      els.button.disabled = false;
      return;
    }

    const keyRes = await fetch('/api/vapid-key');
    if (!keyRes.ok) throw new Error('push is not configured on the server');
    const { public_key: publicKey } = await keyRes.json();

    const subscription = await registration.pushManager.subscribe({
      userVisibleOnly: true,
      applicationServerKey: urlBase64ToUint8Array(publicKey),
    });

    const res = await fetch('/api/subscribe', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...subscription.toJSON(), area: selectedArea }),
    });
    if (!res.ok) throw new Error(`server said ${res.status}`);
    const { area_name: areaName, temporary } = await res.json();
    if (temporary) els.areaNote.textContent = `We'll send you a notification when ${areaName} is fully supported.`;

    showSubscribed();
  } catch (err) {
    els.status.textContent = `Could not enable notifications: ${err.message}`;
    els.button.disabled = false;
  }
}

async function unsubscribe() {
  if (!confirm('Are you sure you want to stop receiving notifications?')) {
    els.pushToggle.checked = true;
    return;
  }
  els.pushToggle.disabled = true;
  try {
    const subscription = await registration.pushManager.getSubscription();
    if (subscription) {
      await fetch('/api/unsubscribe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ endpoint: subscription.endpoint }),
      });
      await subscription.unsubscribe();
    }
    showUnsubscribed();
  } catch (err) {
    els.pushToggle.checked = true;
    els.status.textContent = `Could not turn them off: ${err.message}`;
    els.status.hidden = false;
  } finally {
    els.pushToggle.disabled = false;
  }
}

const THEME_KEY = 'weather-assistant-theme';
const GLITTER_KEY = 'weather-assistant-glitter';
const themeOptions = els.themeMenu.querySelectorAll('[data-theme-option]');

function setTheme(theme) {
  document.body.classList.toggle('glitter-mode', theme === 'glitter');
  document.body.classList.toggle('photo-mode', theme === 'photo');
  showVideo(theme === 'photo' ? photoVideo : null);
  showPhoto();
  for (const option of themeOptions) {
    const selected = option.dataset.themeOption === theme;
    option.setAttribute('aria-pressed', String(selected));
    if (selected) els.themeToggle.textContent = option.textContent;
  }
}

function showThemeMenu(open) {
  els.themeMenu.hidden = !open;
  els.themeToggle.setAttribute('aria-expanded', String(open));
}

try {
  const oldGlitter = localStorage.getItem(GLITTER_KEY) === 'on' ? 'glitter' : 'plain';
  setTheme(localStorage.getItem(THEME_KEY) ?? oldGlitter);
} catch (err) {
  setTheme('plain');
}

// in photo mode, holding the theme button will reveal the picture
const PEEK_DELAY_MS = 400;
let peekTimer = null;
let peeked = false;

els.themeToggle.addEventListener('pointerdown', (event) => {
  peeked = false;
  if (!document.body.classList.contains('photo-mode')) return;
  // keeps getting pointerup while the button is hidden
  els.themeToggle.setPointerCapture(event.pointerId);
  peekTimer = setTimeout(() => {
    peeked = true;
    showThemeMenu(false);
    document.body.classList.add('photo-peek');
  }, PEEK_DELAY_MS);
});

function endPeek() {
  clearTimeout(peekTimer);
  document.body.classList.remove('photo-peek');
}

els.themeToggle.addEventListener('pointerup', endPeek);
els.themeToggle.addEventListener('pointercancel', endPeek);
els.themeToggle.addEventListener('contextmenu', (event) => event.preventDefault());

els.themeToggle.onclick = () => {
  if (peeked) {
    peeked = false;
    return;
  }
  showThemeMenu(els.themeMenu.hidden);
};

for (const option of themeOptions) {
  option.onclick = () => {
    setTheme(option.dataset.themeOption);
    showThemeMenu(false);
    try {
      localStorage.setItem(THEME_KEY, option.dataset.themeOption);
    } catch (err) {
    }
  };
}

document.addEventListener('click', (event) => {
  if (!event.target.closest('.theme-picker')) showThemeMenu(false);
});

// "What's new" dot for people to see the changelog updates
const SEEN_CHANGES_KEY = 'weather-assistant-seen-changes';
const RECENT_CHANGES_DAYS = 14;
let changelog = [];

function newestChange() {
  return changelog.length ? changelog[0].date : null;
}

function showNewsDot(show) {
  els.aboutToggle.classList.toggle('has-news', show);
  els.aboutToggle.setAttribute('aria-label', show ? 'About this app, with new changes' : 'About this app');
}

function changeList(entries) {
  const list = document.createElement('ul');
  list.className = 'changelog';
  for (const { date, text } of entries) {
    const item = document.createElement('li');
    const when = document.createElement('time');
    when.dateTime = date;
    when.textContent = shortDate(date);
    item.append(when, ` ${text}`);
    list.append(item);
  }
  return list;
}

async function loadChangelog() {
  try {
    const res = await fetch('/changelog.json');
    if (!res.ok) return;
    changelog = await res.json();
  } catch (err) {
    return;
  }
  if (!changelog.length) return;

  const cutoff = new Date(Date.now() - RECENT_CHANGES_DAYS * 24 * 60 * 60 * 1000).toISOString().slice(0, 10);
  const recentCount = Math.max(1, changelog.filter((change) => change.date >= cutoff).length);
  const parts = [changeList(changelog.slice(0, recentCount))];
  if (changelog.length > recentCount) {
    const older = document.createElement('details');
    older.className = 'changelog-older';
    const summary = document.createElement('summary');
    summary.textContent = 'Older changes';
    older.append(summary, changeList(changelog.slice(recentCount)));
    parts.push(older);
  }
  els.changelogEntries.replaceChildren(...parts);
  els.changelog.hidden = false;

  try {
    const seen = localStorage.getItem(SEEN_CHANGES_KEY);
    showNewsDot(!els.about.hidden ? false : seen === null || seen < newestChange());
    if (!els.about.hidden) localStorage.setItem(SEEN_CHANGES_KEY, newestChange());
  } catch (err) {
  }
}

els.aboutToggle.onclick = () => {
  const open = els.about.hidden;
  els.about.hidden = !open;
  els.aboutToggle.setAttribute('aria-expanded', String(open));
  if (open && newestChange()) {
    showNewsDot(false);
    try {
      localStorage.setItem(SEEN_CHANGES_KEY, newestChange());
    } catch (err) {
    }
  }
};

const SETTINGS_OPEN_KEY = 'weather-assistant-settings-open';
const settingsDetails = document.getElementById('settings-details');
settingsDetails.open = localStorage.getItem(SETTINGS_OPEN_KEY) !== 'no';
settingsDetails.ontoggle = () => {
  localStorage.setItem(SETTINGS_OPEN_KEY, settingsDetails.open ? 'yes' : 'no');
  updateSettingsSummary();
};

const WEEK_OPEN_KEY = 'weather-assistant-week-open';
els.weekDetails.open = localStorage.getItem(WEEK_OPEN_KEY) === 'yes';
els.weekDetails.ontoggle = () => {
  localStorage.setItem(WEEK_OPEN_KEY, els.weekDetails.open ? 'yes' : 'no');
};

els.clockSelect.value = clockSetting();
els.clockSelect.onchange = () => {
  localStorage.setItem(CLOCK_KEY, els.clockSelect.value);
  for (const option of els.morningTimeSelect.options) option.text = displayTime(option.value);
  loadForecast(forecastDay);
  loadNearTermForecast();
};

function updateSettingsSummary() {
  const parts = [];
  const mainArea = els.areaSelect.selectedOptions[0];
  if (mainArea) parts.push(mainArea.textContent);
  if (!els.pushSettings.hidden) parts.push('🔔 On');
  if (!els.button.hidden) parts.push('🔕 Off');
  els.settingsSummary.textContent = parts.join(' · ');
}

showInAppBanner();
loadChangelog();

setUpAreas()
  .catch(() => { /* if can't load areas we don't crash the page*/ })
  .then(loadForecast)
  .then(loadNearTermForecast)
  .then(() => {
    setUpPush();
    scheduleNearTermForecastPoll();
  });
