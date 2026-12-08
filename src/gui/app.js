const $ = (selector) => document.querySelector(selector);
const taskButtons = [...document.querySelectorAll("[data-action]")];
let lastLogId = 0;
let searchTimer;

function showDate(date) {
  return date.toLocaleDateString("en-CA");
}

function setDefaultDates() {
  const dateFrom = $("#date-from");
  const dateTo = $("#date-to");
  if (!dateFrom || !dateTo) return;
  const today = new Date();
  const weekAgo = new Date(today);
  weekAgo.setDate(today.getDate() - 7);
  dateTo.value = showDate(today);
  dateFrom.value = showDate(weekAgo);
}

function dateForApi(value) {
  if (!value) return "";
  const [year, month, day] = value.split("-");
  return `${day}/${month}/${year}`;
}

function formatEmissionDate(raw) {
  if (!raw) return "—";
  const match = String(raw).match(/^(\d{4})-(\d{2})-(\d{2})[T ](\d{2}:\d{2})/);
  if (match) return `${match[3]}/${match[2]}/${match[1]} ${match[4]}`;
  return raw;
}

function formatTotal(value) {
  if (value == null || value === "") return "—";
  const num = Number(value);
  if (Number.isNaN(num)) return String(value);
  return `Q ${num.toLocaleString("es-GT", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

async function request(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "La solicitud no pudo completarse.");
  return data;
}

function updateTaskState(data) {
  const hasError = Boolean(data.result && data.result.error);
  const dotClass = `dot${data.running ? " busy" : hasError ? " error" : ""}`;
  if ($("#state-dot")) $("#state-dot").className = dotClass;
  if ($("#top-dot")) $("#top-dot").className = dotClass;
  if ($("#top-status")) {
    $("#top-status").textContent = data.running ? "En ejecución…" : hasError ? "Con error" : "Listo";
  }

  let msg = data.message;
  if (!data.running && data.result && data.result.reporte) {
    msg = `${data.message} ${data.result.reporte}`;
  }
  if ($("#state-message")) $("#state-message").textContent = msg;
  taskButtons.forEach((button) => { button.disabled = data.running; });
}

function appendLogs(logs) {
  const activity = $("#activity");
  if (!activity || !logs.length) return;
  if (activity.querySelector(".activity-empty")) activity.replaceChildren();
  logs.forEach((entry) => {
    const row = document.createElement("div");
    row.className = "activity-row";
    const time = document.createElement("span");
    time.className = "activity-time";
    time.textContent = entry.time;
    const message = document.createElement("span");
    message.className = `activity-message ${entry.level.toLowerCase()}`;
    message.textContent = entry.message;
    row.append(time, message);
    activity.append(row);
    lastLogId = Math.max(lastLogId, entry.id);
  });
  while (activity.children.length > 80) activity.firstElementChild.remove();
  activity.scrollTop = activity.scrollHeight;
}

async function pollStatus() {
  try {
    const data = await request(`/api/status?after=${lastLogId}`);
    updateTaskState(data);
    appendLogs(data.logs);
    if ($("#portal-link")) $("#portal-link").href = data.portal_url;
    if (data.last_log_id > lastLogId) lastLogId = data.last_log_id;
  } catch (error) {
    if ($("#state-message")) $("#state-message").textContent = error.message;
    if ($("#state-dot")) $("#state-dot").className = "dot error";
    if ($("#top-dot")) $("#top-dot").className = "dot error";
    if ($("#top-status")) $("#top-status").textContent = "Sin conexión";
  }
}

async function loadInvoices() {
  const needsSummary = Boolean($("#count-total"));
  const body = $("#invoice-rows");
  if (!needsSummary && !body) return;

  const params = new URLSearchParams({
    q: $("#invoice-search")?.value.trim() || "",
    state: $("#invoice-state")?.value || ""
  });

  try {
    const data = await request(`/api/invoices?${params}`);
    if (needsSummary) {
      const counts = { VALIDADA: 0, PENDIENTE_SUBIDA: 0, ERROR: 0 };
      data.invoices.forEach((invoice) => {
        if (Object.hasOwn(counts, invoice.estado)) counts[invoice.estado] += 1;
      });
      $("#count-total").textContent = data.invoices.length;
      $("#count-valid").textContent = counts.VALIDADA;
      $("#count-pending").textContent = counts.PENDIENTE_SUBIDA;
      $("#count-error").textContent = counts.ERROR;
    }

    if (!body) return;
    if (!data.invoices.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">No hay facturas que coincidan con el filtro.</td></tr>';
      return;
    }

    body.replaceChildren(...data.invoices.map((invoice) => {
      const row = document.createElement("tr");

      const tdDate = document.createElement("td");
      tdDate.textContent = formatEmissionDate(invoice.fecha_emision);

      const tdNit = document.createElement("td");
      tdNit.textContent = invoice.nit_emisor || "—";

      const tdEmisor = document.createElement("td");
      tdEmisor.className = "col-emisor";
      tdEmisor.textContent = invoice.nombre_emisor || "—";
      tdEmisor.title = tdEmisor.textContent;

      const tdTotal = document.createElement("td");
      tdTotal.className = "col-num";
      tdTotal.textContent = formatTotal(invoice.total);

      const tdState = document.createElement("td");
      const badge = document.createElement("span");
      const st = invoice.estado || "";
      badge.className = `badge${st === "VALIDADA" || st === "SUBIDA" ? " ok" : st === "ERROR" ? " bad" : st === "PENDIENTE_SUBIDA" ? " warn" : ""}`;
      badge.textContent = st || "—";
      tdState.append(badge);

      const tdUuid = document.createElement("td");
      tdUuid.className = "col-uuid";
      tdUuid.textContent = invoice.uuid || "—";
      tdUuid.title = invoice.uuid ? "Clic para copiar UUID" : "";
      if (invoice.uuid) {
        tdUuid.addEventListener("click", () => {
          navigator.clipboard?.writeText(invoice.uuid);
          const prev = tdUuid.textContent;
          tdUuid.textContent = "Copiado ✓";
          setTimeout(() => { tdUuid.textContent = prev; }, 1200);
        });
      }

      row.append(tdDate, tdNit, tdEmisor, tdTotal, tdState, tdUuid);
      return row;
    }));
  } catch (error) {
    if (!body) return;
    body.innerHTML = "";
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = 6;
    cell.className = "empty";
    cell.textContent = error.message;
    row.append(cell);
    body.append(row);
  }
}

async function startTask(action) {
  if (action === "download" && !window.confirm(
    "¿Iniciar la consulta del SAT y descargar los comprobantes del rango indicado?")) return;
  if (action === "upload" && !window.confirm(
    "¿Enviar al destino las facturas pendientes?")) return;

  const payload = {
    action,
    dateFrom: dateForApi($("#date-from")?.value || ""),
    dateTo: dateForApi($("#date-to")?.value || ""),
    headless: Boolean($("#headless")?.checked)
  };
  taskButtons.forEach((button) => { button.disabled = true; });
  try {
    await request("/api/tasks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload)
    });
    await pollStatus();
  } catch (error) {
    window.alert(error.message);
    taskButtons.forEach((button) => { button.disabled = false; });
  }
}

taskButtons.forEach((button) => {
  button.addEventListener("click", () => startTask(button.dataset.action));
});
$("#invoice-search")?.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(loadInvoices, 250);
});
$("#invoice-state")?.addEventListener("change", loadInvoices);

setDefaultDates();
pollStatus();
loadInvoices();
setInterval(pollStatus, 1200);
if ($("#count-total") || $("#invoice-rows")) {
  setInterval(loadInvoices, 8000);
}
