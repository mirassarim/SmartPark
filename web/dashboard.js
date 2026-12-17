"use strict";

const byId = (id) => document.getElementById(id);
const lot = byId("lot");
const source = byId("source");
const labels = { available: "Свободно", reserved: "Бронь", occupied: "Занято" };
const eventLabels = {
  "reservation.created": "Место забронировано",
  "reservation.cancelled": "Бронь отменена",
  "reservation.expired": "Бронь истекла",
};
const requestKeys = new Map();
const pendingReadings = new Map();
let spots = [];
let selectedId = null;
let busy = false;
let refreshVersion = 0;

class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, { ...options, signal: AbortSignal.timeout(9000) });
  const body = await response.json();
  if (!response.ok) {
    const detail = typeof body.detail === "string" ? body.detail : "Проверьте параметры запроса.";
    throw new ApiError(response.status, detail);
  }
  return body;
}

function message(text, error = false) {
  byId("message").textContent = text;
  byId("message").classList.toggle("error", error);
}

function renderSelection() {
  const spot = spots.find((item) => item.id === selectedId);
  byId("actions").disabled = busy || !spot;
  byId("simulator").disabled = busy || !spot;
  byId("reserve").disabled = spot?.state !== "available";
  byId("cancel").disabled = !spot?.reservation_id;
  byId("spot-title").textContent = spot ? `Место ${spot.label}` : "Выберите место";
  if (!spot) {
    byId("spot-details").textContent = "Нажмите на место на карте.";
    return;
  }
  const deadline = spot.expires_at ? ` · бронь до ${new Date(spot.expires_at).toLocaleTimeString()}` : "";
  byId("spot-details").textContent = `${labels[spot.state]} · показание №${spot.last_sensor_sequence}${deadline}`;
}

function renderSpots() {
  const container = byId("spots");
  const existing = new Map(Array.from(container.children, (node) => [Number(node.dataset.id), node]));
  const counts = { available: 0, reserved: 0, occupied: 0 };
  for (const spot of spots) {
    counts[spot.state]++;
    const node = existing.get(spot.id) || byId("spot-template").content.firstElementChild.cloneNode(true);
    node.dataset.id = spot.id;
    node.className = `spot ${spot.state}`;
    node.setAttribute("aria-pressed", spot.id === selectedId);
    node.querySelector(".spot-label").textContent = spot.label;
    node.querySelector(".spot-state").textContent = labels[spot.state];
    if (!existing.delete(spot.id)) container.append(node);
  }
  for (const node of existing.values()) node.remove();
  for (const [key, count] of Object.entries(counts)) {
    byId(`${key}-count`).textContent = spots.length ? count : "–";
  }
  renderSelection();
}

function renderEvents(events) {
  const rows = events.map((event) => {
    const row = document.createElement("tr");
    const label = spots.find((spot) => spot.id === event.spot_id)?.label || event.spot_id;
    const detail = event.kind === "sensor.applied"
      ? `Датчик №${event.payload.sequence}: ${event.payload.occupied ? "занято" : "свободно"}`
      : eventLabels[event.kind] || event.kind;
    for (const value of [new Date(event.occurred_at).toLocaleTimeString(), label, detail]) {
      row.insertCell().textContent = value;
    }
    return row;
  });
  byId("events").replaceChildren(...rows);
  byId("events-table").hidden = !rows.length;
  byId("events-status").textContent = rows.length ? "" : "Событий пока нет.";
}

async function refresh() {
  if (!lot.value) return;
  const version = ++refreshVersion;
  const root = `/api/lots/${lot.value}`;
  const [catalog, journal] = await Promise.allSettled([
    api(`${root}/spots?source=${source.value}`),
    api(`${root}/activity?limit=12`),
  ]);
  if (version !== refreshVersion) return;
  if (catalog.status === "fulfilled") {
    spots = catalog.value.spots;
    byId("catalog-status").textContent = catalog.value.is_replica ? "Чтение с реплики" : "Чтение с основной БД";
  } else {
    spots = [];
    byId("catalog-status").textContent = "Источник данных недоступен";
  }
  renderSpots();
  byId("connection").textContent = journal.status === "fulfilled" ? "На связи" : "Нет связи с API";
  if (journal.status === "fulfilled") {
    renderEvents(journal.value);
  } else {
    renderEvents([]);
    byId("events-status").textContent = "Журнал временно недоступен.";
  }
}

async function run(action) {
  const spot = spots.find((item) => item.id === selectedId);
  if (busy || !spot) return;
  const lotId = Number(lot.value);
  busy = true;
  message("");
  renderSelection();
  try {
    message(await action(lotId, spot));
  } catch (error) {
    message(error instanceof ApiError ? error.message : "Связь прервалась. Повторите действие.", true);
  } finally {
    await refresh();
    busy = false;
    renderSelection();
  }
}

byId("spots").addEventListener("click", (event) => {
  const node = event.target.closest("button[data-id]");
  if (!node) return;
  selectedId = Number(node.dataset.id);
  renderSpots();
});

byId("reserve").addEventListener("click", () => run(async (lotId, spot) => {
  const duration = byId("duration");
  if (!duration.reportValidity()) return "";
  const hold = Number(duration.value);
  const scope = `${lotId}/${spot.id}/${hold}`;
  const key = requestKeys.get(scope) || crypto.randomUUID();
  requestKeys.set(scope, key);
  try {
    const reservation = await api(`/api/lots/${lotId}/spots/${spot.id}/reservations`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Idempotency-Key": key },
      body: JSON.stringify({ hold_seconds: hold }),
    });
    requestKeys.delete(scope);
    return reservation.status === "active"
      ? `Бронь до ${new Date(reservation.expires_at).toLocaleTimeString()}.` : "Срок предыдущей брони завершён.";
  } catch (error) {
    if (error instanceof ApiError && error.status < 500) requestKeys.delete(scope);
    throw error;
  }
}));

byId("cancel").addEventListener("click", () => run(async (lotId, spot) => {
  const result = await api(`/api/lots/${lotId}/reservations/${spot.reservation_id}`, { method: "DELETE" });
  return result.status === "cancelled" ? "Бронь отменена." : "Срок брони уже завершён.";
}));

async function sendReading(lotId, spot, occupied) {
  const scope = `${lotId}/${spot.id}/${occupied}`;
  let body = pendingReadings.get(scope);
  if (!body) {
    const catalog = await api(`/api/lots/${lotId}/spots?source=primary`);
    const current = catalog.spots.find((item) => item.id === spot.id);
    body = {
      lot_id: lotId, spot_id: spot.id, occupied,
      event_id: crypto.randomUUID(), sequence: Math.max(Date.now(), current.last_sensor_sequence + 1),
      observed_at: new Date().toISOString(),
    };
    pendingReadings.set(scope, body);
  }
  await api("/api/sensors/readings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  pendingReadings.delete(scope);
  return "Брокер принял показание. Карта обновится после обработки.";
}

byId("arrive").addEventListener("click", () => run((lotId, spot) => sendReading(lotId, spot, true)));
byId("leave").addEventListener("click", () => run((lotId, spot) => sendReading(lotId, spot, false)));
lot.addEventListener("change", () => {
  selectedId = null;
  spots = [];
  renderSpots();
  message("");
  void refresh();
});
source.addEventListener("change", () => void refresh());

async function poll() {
  try {
    if (!lot.options.length) {
      for (const item of await api("/api/lots")) lot.add(new Option(item.name, item.id));
    }
    await refresh();
  } catch {
    byId("connection").textContent = "Нет связи с API";
  } finally {
    setTimeout(poll, 2000);
  }
}

void poll();
