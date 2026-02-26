const monthsInput = document.getElementById("months");
const priorityFilter = document.getElementById("priority-filter");
const minScoreFilter = document.getElementById("min-score-filter");
const searchFilter = document.getElementById("search-filter");
const sortBySelect = document.getElementById("sort-by");
const sortDirSelect = document.getElementById("sort-dir");
const rowsPerPageSelect = document.getElementById("rows-per-page");
const prevPageBtn = document.getElementById("prev-page");
const nextPageBtn = document.getElementById("next-page");
const pageIndicator = document.getElementById("page-indicator");
const periodEl = document.getElementById("period");
const statusEl = document.getElementById("status");
const tableBody = document.querySelector("#priority-table tbody");
const tableSortButtons = document.querySelectorAll(".table-sort-btn");
const sortableHeaderCells = document.querySelectorAll("th[data-sort-col]");
const repeatViolationsHeader = document.getElementById("repeat-violations-header");
const repeatViolationsSortOption = document.getElementById("sort-repeat-violations-option");
const issueFilterButtons = document.querySelectorAll(".issue-tab");

const propertyModal = document.getElementById("property-modal");
const propertyModalBody = document.getElementById("property-modal-body");
const closePropertyModalBtn = document.getElementById("close-property-modal");

const findingModal = document.getElementById("finding-modal");
const findingForm = document.getElementById("finding-form");
const findingPropertyId = document.getElementById("finding-property-id");
const findingTarget = document.getElementById("finding-target");
const closeFindingModalBtn = document.getElementById("close-finding-modal");

const summaryModal = document.getElementById("summary-modal");
const summaryModalBody = document.getElementById("summary-modal-body");
const summaryModalTarget = document.getElementById("summary-modal-target");
const closeSummaryModalBtn = document.getElementById("close-summary-modal");

const assignmentModal = document.getElementById("assignment-modal");
const closeAssignmentModalBtn = document.getElementById("close-assignment-modal");
const assignmentForm = document.getElementById("assignment-form");
const assignmentPropertyId = document.getElementById("assignment-property-id");
const assignmentTeam = document.getElementById("assignment-team");
const assignmentWorker = document.getElementById("assignment-worker");
const assignmentNotes = document.getElementById("assignment-notes");
const assignmentModalTarget = document.getElementById("assignment-modal-target");

const scoreInfoButton = document.getElementById("score-info-button");
const scoreInfoModal = document.getElementById("score-info-modal");
const closeScoreInfoModalBtn = document.getElementById("close-score-info-modal");

let modalTrigger = null;
let allPriorities = [];
let filteredPriorities = [];
let currentPage = 1;
let activeSortBy = sortBySelect.value || "priority";
let activeSortDir = sortDirSelect.value === "asc" ? "asc" : "desc";
let showRepeatViolationsColumn = true;
let activeIssueFilter = "ALL";
const PRIORITY_RANK = { Criterial: 4, High: 3, Medium: 2, Low: 1 };
const ISSUE_LABELS = {
  heat: "Heat",
  structural: "Structural",
  pests: "Pests",
  utilities: "Utilities/Water",
  vacancy: "Vacancy/Blight",
  landlord: "Landlord Responsiveness",
  other: "Other",
};

function esc(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function normalizeDate(payload, key) {
  if (!payload[key]) {
    delete payload[key];
    return;
  }
  payload[key] = `${payload[key]}T00:00:00+00:00`;
}

function priorityClass(priority) {
  const key = String(priority).toLowerCase();
  if (key === "criterial") return "tag criterial";
  if (key === "high") return "tag high";
  if (key === "medium") return "tag medium";
  return "tag low";
}

function propertyLabel(row) {
  return `${row.address}, ${row.city} ${row.zip_code}`;
}

function normalizeIssueKey(raw) {
  const text = String(raw || "")
    .trim()
    .toLowerCase()
    .replaceAll(" ", "_");
  if (text.includes("landlord") || text.includes("owner") || text.includes("management")) return "landlord";
  if (text.includes("structur")) return "structural";
  if (text.includes("pest")) return "pests";
  if (text.includes("heat")) return "heat";
  if (text.includes("water") || text.includes("utility") || text.includes("electric") || text.includes("gas") || text.includes("sewer")) return "utilities";
  if (text.includes("vacant") || text.includes("abandon") || text.includes("blight") || text.includes("boarded") || text.includes("dump")) return "vacancy";
  if (
    text.includes("other")
  ) {
    return "other";
  }
  if (text === "other") return "other";
  return "other";
}

async function getJson(url) {
  const res = await fetch(url);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || "Request failed");
  return body;
}

async function postJson(url, payload) {
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || "Request failed");
  return body;
}

async function patchJson(url, payload) {
  const res = await fetch(url, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || "Request failed");
  return body;
}

function getRowsPerPage() {
  const n = Number(rowsPerPageSelect.value || 10);
  return Number.isNaN(n) || n <= 0 ? 10 : n;
}

function totalPages() {
  return Math.max(1, Math.ceil(filteredPriorities.length / getRowsPerPage()));
}

function renderPriorities(items) {
  tableBody.innerHTML = "";
  if (!items.length) {
    const visibleCols = showRepeatViolationsColumn ? 8 : 7;
    tableBody.innerHTML = `<tr><td colspan="${visibleCols}">No properties found for the selected filters.</td></tr>`;
    return;
  }

  for (const row of items) {
    const label = propertyLabel(row);
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><span class="${priorityClass(row.priority)}">${esc(row.priority)}</span></td>
      <td>${esc(label)}</td>
      <td>${Number(row.score).toFixed(1)} / 100</td>
      <td>${row.complaints_per_unit}</td>
      <td>${esc(primaryIssueLabel(row))}</td>
      ${showRepeatViolationsColumn ? `<td class="repeat-violations-cell">${row.repeat_violations}</td>` : ""}
      <td>${row.open_case_days ?? "N/A"}</td>
      <td>
        <div class="action-group">
          <button type="button" class="row-action add-finding-action" data-property-id="${row.property_id}" data-property-label="${esc(label)}">Add Finding</button>
          <button type="button" class="row-action details-action secondary" data-property-id="${row.property_id}">View Details</button>
          <button type="button" class="row-action assignment-action secondary" data-property-id="${row.property_id}" data-property-label="${esc(label)}">Assign Worker</button>
          <button type="button" class="row-action summary-action secondary" data-property-id="${row.property_id}" data-property-label="${esc(label)}">View Summary</button>
        </div>
      </td>
    `;
    tableBody.appendChild(tr);
  }
}

function setRepeatViolationsVisibility(show) {
  showRepeatViolationsColumn = !!show;
  if (repeatViolationsHeader) {
    repeatViolationsHeader.style.display = showRepeatViolationsColumn ? "" : "none";
  }
  if (repeatViolationsSortOption) {
    repeatViolationsSortOption.hidden = !showRepeatViolationsColumn;
    repeatViolationsSortOption.disabled = !showRepeatViolationsColumn;
  }
  if (!showRepeatViolationsColumn && activeSortBy === "repeat_violations") {
    activeSortBy = "score";
    activeSortDir = "desc";
  }
}

function renderPagination() {
  const pages = totalPages();
  if (currentPage > pages) currentPage = pages;
  if (currentPage < 1) currentPage = 1;
  const perPage = getRowsPerPage();
  const start = (currentPage - 1) * perPage;
  renderPriorities(filteredPriorities.slice(start, start + perPage));
  pageIndicator.textContent = `Page ${currentPage} of ${pages}`;
  prevPageBtn.disabled = currentPage <= 1;
  nextPageBtn.disabled = currentPage >= pages;
}

function updateSortUI() {
  sortBySelect.value = activeSortBy;
  sortDirSelect.value = activeSortDir;
  for (const th of sortableHeaderCells) {
    th.setAttribute("aria-sort", "none");
  }
  for (const btn of tableSortButtons) {
    const key = btn.getAttribute("data-sort-key");
    const label = btn.getAttribute("data-sort-label") || key;
    const indicator = btn.querySelector(".sort-indicator");
    if (key === activeSortBy) {
      const dirWord = activeSortDir === "asc" ? "ascending" : "descending";
      const arrow = activeSortDir === "asc" ? "▲" : "▼";
      btn.setAttribute("aria-label", `${label}, sorted ${dirWord}. Activate to reverse sort.`);
      if (indicator) indicator.textContent = arrow;
      const th = btn.closest("th[data-sort-col]");
      if (th) th.setAttribute("aria-sort", dirWord);
    } else {
      btn.setAttribute("aria-label", `${label}. Activate to sort.`);
      if (indicator) indicator.textContent = "";
    }
  }
}

function applyDashboardFilters(resetPage = true) {
  const selectedPriority = priorityFilter.value;
  const minScore = Number(minScoreFilter.value || 0);
  const searchText = (searchFilter.value || "").trim().toLowerCase();

  filteredPriorities = allPriorities.filter((row) => {
    if (selectedPriority !== "ALL" && row.priority !== selectedPriority) return false;
    if (activeIssueFilter !== "ALL" && primaryIssueKey(row) !== activeIssueFilter) return false;
    if (Number(row.score) < minScore) return false;
    if (searchText) {
      const haystack = `${row.address} ${row.city} ${row.zip_code}`.toLowerCase();
      if (!haystack.includes(searchText)) return false;
    }
    return true;
  });

  const sortBy = activeSortBy;
  const sortDir = activeSortDir === "asc" ? 1 : -1;
  filteredPriorities.sort((a, b) => {
    let left;
    let right;
    if (sortBy === "priority") {
      left = PRIORITY_RANK[a.priority] || 0;
      right = PRIORITY_RANK[b.priority] || 0;
    } else if (sortBy === "property") {
      left = propertyLabel(a).toLowerCase();
      right = propertyLabel(b).toLowerCase();
    } else if (sortBy === "primary_issue") {
      left = primaryIssueLabel(a).toLowerCase();
      right = primaryIssueLabel(b).toLowerCase();
    } else {
      left = Number(a[sortBy] ?? -1);
      right = Number(b[sortBy] ?? -1);
    }
    if (left === right) return Number(b.score) - Number(a.score);
    if (sortBy === "primary_issue" || sortBy === "property") return left.localeCompare(right) * sortDir;
    return (left - right) * sortDir;
  });

  if (resetPage) currentPage = 1;
  updateSortUI();
  updateIssueFilterUI();
  renderPagination();
  statusEl.textContent = `${filteredPriorities.length} Philadelphia properties match current filters.`;
}

function openModal(modal) {
  modalTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  modal.classList.remove("hidden");
  if (modal === scoreInfoModal) scoreInfoButton.setAttribute("aria-expanded", "true");
  const closeButton = modal.querySelector("button");
  if (closeButton instanceof HTMLElement) closeButton.focus();
}

function closeModal(modal) {
  modal.classList.add("hidden");
  if (modal === scoreInfoModal) scoreInfoButton.setAttribute("aria-expanded", "false");
  if (modalTrigger) {
    modalTrigger.focus();
    modalTrigger = null;
  }
}

function renderProfileList(items, formatter) {
  if (!items.length) return '<p class="muted">None recorded.</p>';
  return `<ul class="profile-list">${items.map((item) => `<li>${formatter(item)}</li>`).join("")}</ul>`;
}

async function showPropertyDetails(propertyId) {
  try {
    const data = await getJson(`/api/properties/${propertyId}/details`);
    const p = data.property;
    propertyModalBody.innerHTML = `
      <div class="profile-grid">
        <div><strong>Address:</strong> ${esc(p.address)}, ${esc(p.city)} ${esc(p.zip_code)}</div>
        <div><strong>Year Built:</strong> ${p.year_built ?? "N/A"}</div>
        <div><strong>Total Units:</strong> ${p.total_units}</div>
        <div><strong>Ownership Info:</strong> ${esc(p.ownership_info || "N/A")}</div>
        <div><strong>Land Use:</strong> ${esc(p.land_use || "N/A")}</div>
        <div><strong>Market Value:</strong> ${p.market_value ?? "N/A"}</div>
        <div><strong>Assessed Value:</strong> ${p.assessed_value ?? "N/A"}</div>
        <div><strong>Rental License:</strong> ${esc(p.rental_license_status || "Unknown")}</div>
        <div><strong>License Number:</strong> ${esc(p.rental_license_number || "N/A")}</div>
        <div><strong>License Expiration:</strong> ${esc(p.rental_license_expiration || "N/A")}</div>
        <div><strong>Assigned Team:</strong> ${esc(p.assigned_team || "Unassigned")}</div>
        <div><strong>Assigned Worker:</strong> ${esc(p.assigned_worker || "Unassigned")}</div>
        <div><strong>Last Inspection Date:</strong> ${esc(p.last_inspection_date || "Never")}</div>
      </div>
      <h3>Permit History</h3>
      ${renderProfileList(
        data.permit_history || [],
        (item) => `#${esc(item.permit_number)} (${esc(item.permit_type)}) - ${esc(item.status)}${item.issued_date ? `, issued ${esc(item.issued_date)}` : ""}${item.notes ? `, notes: ${esc(item.notes)}` : ""}`
      )}
      <h3>Prior Inspections</h3>
      ${renderProfileList(
        data.prior_inspections || [],
        (item) => `${esc(item.finding_date)} - ${esc(item.finding_type)} (severity ${item.severity}): ${esc(item.summary)}`
      )}
    `;
    openModal(propertyModal);
  } catch (err) {
    statusEl.textContent = err.message;
  }
}

function openFindingModal(propertyId, propertyLabel) {
  findingForm.reset();
  findingPropertyId.value = propertyId;
  findingTarget.textContent = `Property: ${propertyLabel}`;
  openModal(findingModal);
}

function plainIssueList(row) {
  const items = Array.isArray(row.top_issues) ? row.top_issues.filter(Boolean) : [];
  if (!items.length) return "general housing concerns";
  if (items.length === 1) return items[0];
  if (items.length === 2) return `${items[0]} and ${items[1]}`;
  return `${items[0]}, ${items[1]}, and ${items[2]}`;
}

function primaryIssue(row) {
  if (row && row.primary_issue_label) return String(row.primary_issue_label);
  const items = Array.isArray(row.top_issues) ? row.top_issues.filter(Boolean) : [];
  return items.length ? items[0] : "other";
}

function primaryIssueKey(row) {
  if (row && row.primary_issue_key) return String(row.primary_issue_key);
  return normalizeIssueKey(primaryIssue(row));
}

function primaryIssueLabel(row) {
  const key = primaryIssueKey(row);
  return ISSUE_LABELS[key] || "Other";
}

function updateIssueFilterUI() {
  for (const button of issueFilterButtons) {
    const key = button.getAttribute("data-issue-filter") || "ALL";
    const active = key === activeIssueFilter;
    button.classList.toggle("active", active);
    button.setAttribute("aria-pressed", active ? "true" : "false");
  }
}

function buildSummaryParagraphs(row, details) {
  const p1 = `This property is currently ${row.priority} priority with a predictive risk score of ${Number(row.score).toFixed(1)} out of 100. Over the last 24 months, it received ${row.complaints_24m} complaints across ${row.total_units} units (${row.complaints_per_unit} complaints per unit), with the strongest pattern in ${plainIssueList(row)}.`;
  const p2 = `The score reflects unit-adjusted risk pressure, open-case burden, complaint severity, and housing-quality safety domains so city teams can intervene before conditions escalate.`;
  const licenseText = row.rental_license_status || "Unknown";
  const quotes = Array.isArray(row.complaint_quotes) ? row.complaint_quotes.filter(Boolean).slice(0, 2) : [];
  let p3 = `Rental license status is ${licenseText}. Neighborhood context for ZIP ${row.zip_code} shows demand index ${row.demand_index ?? 0}, supply index ${row.supply_index ?? 0}, and context index ${row.context_index ?? 0}. No recent inspection finding is on file, so the next inspection should confirm active hazards, required repairs, and compliance status.`;
  if (details && Array.isArray(details.prior_inspections) && details.prior_inspections.length) {
    const latest = details.prior_inspections[0];
    p3 = `Latest recorded finding (${latest.finding_date}) notes: ${latest.summary}. Given rental license status ${licenseText} and local context index ${row.context_index ?? 0}, follow-up should verify correction of hazards and document whether enforcement escalation is needed.`;
  }
  const quoteParagraph = quotes.length ? `Complaint highlights: "${quotes.join('" | "')}"` : "";
  return quoteParagraph ? [p1, p2, quoteParagraph, p3] : [p1, p2, p3];
}

function renderSummaryParagraphs(paragraphs) {
  summaryModalBody.innerHTML = "";
  for (const paragraph of paragraphs) {
    const p = document.createElement("p");
    p.textContent = paragraph;
    summaryModalBody.appendChild(p);
  }
}

async function openSummaryModal(propertyId, propertyLabel, row) {
  summaryModalTarget.textContent = `Property: ${propertyLabel}`;
  let details = null;
  try {
    details = await getJson(`/api/properties/${propertyId}/details`);
  } catch {
    details = null;
  }
  renderSummaryParagraphs(buildSummaryParagraphs(row, details));
  openModal(summaryModal);
}

function openAssignmentModal(propertyId, propertyLabel, row) {
  assignmentPropertyId.value = propertyId;
  assignmentTeam.value = row.assigned_team || "";
  assignmentWorker.value = row.assigned_worker || "";
  assignmentNotes.value = row.worker_notes || "";
  assignmentModalTarget.textContent = `Property: ${propertyLabel}`;
  openModal(assignmentModal);
}

async function loadDashboard() {
  try {
    const months = Number(monthsInput.value || 24);
    const query = new URLSearchParams();
    query.set("months", String(months));
    const data = await getJson(`/api/dashboard?${query.toString()}`);
    allPriorities = data.priorities || [];
    setRepeatViolationsVisibility(allPriorities.some((row) => Number(row.repeat_violations || 0) > 0));
    periodEl.textContent = `Period: ${data.period.start_utc} through ${data.period.end_utc}`;
    applyDashboardFilters(true);
  } catch (err) {
    statusEl.textContent = err.message;
  }
}

findingForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = Object.fromEntries(new FormData(findingForm).entries());
  normalizeDate(payload, "finding_date");
  try {
    await postJson("/api/findings", payload);
    closeModal(findingModal);
    statusEl.textContent = "Finding saved.";
    await loadDashboard();
  } catch (err) {
    statusEl.textContent = err.message;
  }
});

assignmentForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const propertyId = assignmentPropertyId.value;
  if (!propertyId) return;
  try {
    await patchJson(`/api/properties/${propertyId}/assignment`, {
      assigned_team: assignmentTeam.value,
      assigned_worker: assignmentWorker.value,
      worker_notes: assignmentNotes.value,
    });
    closeModal(assignmentModal);
    statusEl.textContent = "Worker assignment updated.";
    await loadDashboard();
  } catch (err) {
    statusEl.textContent = err.message;
  }
});

document.getElementById("refresh-dashboard").addEventListener("click", loadDashboard);
monthsInput.addEventListener("change", loadDashboard);
priorityFilter.addEventListener("change", () => applyDashboardFilters(true));
minScoreFilter.addEventListener("input", () => applyDashboardFilters(true));
searchFilter.addEventListener("input", () => applyDashboardFilters(true));
sortBySelect.addEventListener("change", () => {
  activeSortBy = sortBySelect.value || "priority";
  applyDashboardFilters(true);
});
sortDirSelect.addEventListener("change", () => {
  activeSortDir = sortDirSelect.value === "asc" ? "asc" : "desc";
  applyDashboardFilters(true);
});
rowsPerPageSelect.addEventListener("change", () => applyDashboardFilters(true));
prevPageBtn.addEventListener("click", () => {
  currentPage -= 1;
  renderPagination();
});
nextPageBtn.addEventListener("click", () => {
  currentPage += 1;
  renderPagination();
});

for (const button of tableSortButtons) {
  button.addEventListener("click", () => {
    const key = button.getAttribute("data-sort-key");
    if (!key) return;
    if (activeSortBy === key) {
      activeSortDir = activeSortDir === "asc" ? "desc" : "asc";
    } else {
      activeSortBy = key;
      activeSortDir = "desc";
    }
    applyDashboardFilters(true);
  });
}

for (const button of issueFilterButtons) {
  button.addEventListener("click", () => {
    activeIssueFilter = button.getAttribute("data-issue-filter") || "ALL";
    applyDashboardFilters(true);
  });
}

tableBody.addEventListener("click", (event) => {
  const target = event.target;
  if (!(target instanceof HTMLElement) || !target.classList.contains("row-action")) return;

  const propertyId = target.getAttribute("data-property-id");
  if (!propertyId) return;

  if (target.classList.contains("summary-action")) {
    const propertyLabel = target.getAttribute("data-property-label") || "Property";
    const row = allPriorities.find((item) => String(item.property_id) === String(propertyId));
    if (!row) return;
    openSummaryModal(propertyId, propertyLabel, row);
    return;
  }
  if (target.classList.contains("add-finding-action")) {
    openFindingModal(propertyId, target.getAttribute("data-property-label") || `Property ID ${propertyId}`);
    return;
  }
  if (target.classList.contains("details-action")) {
    showPropertyDetails(propertyId);
    return;
  }
  if (target.classList.contains("assignment-action")) {
    const row = allPriorities.find((item) => String(item.property_id) === String(propertyId));
    if (!row) return;
    openAssignmentModal(propertyId, target.getAttribute("data-property-label") || `Property ID ${propertyId}`, row);
  }
});

closePropertyModalBtn.addEventListener("click", () => closeModal(propertyModal));
closeFindingModalBtn.addEventListener("click", () => closeModal(findingModal));
closeSummaryModalBtn.addEventListener("click", () => closeModal(summaryModal));
closeAssignmentModalBtn.addEventListener("click", () => closeModal(assignmentModal));
closeScoreInfoModalBtn.addEventListener("click", () => closeModal(scoreInfoModal));
scoreInfoButton.addEventListener("click", () => openModal(scoreInfoModal));

for (const modal of [propertyModal, findingModal, summaryModal, assignmentModal, scoreInfoModal]) {
  modal.addEventListener("click", (event) => {
    if (event.target === modal) closeModal(modal);
  });
}

document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape") return;
  for (const modal of [propertyModal, findingModal, summaryModal, assignmentModal, scoreInfoModal]) {
    if (!modal.classList.contains("hidden")) {
      closeModal(modal);
      break;
    }
  }
});

(async () => {
  await loadDashboard();
})();
