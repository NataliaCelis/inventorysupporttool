"use strict";
const $ = (id) => document.getElementById(id);
// Add ?compact to the URL for a tighter layout that fits one square screenshot.
if (new URLSearchParams(location.search).has("compact")) document.documentElement.classList.add("compact");
// Phones: a narrow screen, and a touch screen (where focusing a search box pops up the keyboard).
const PHONE = matchMedia("(max-width: 560px)").matches,
  TOUCH = matchMedia("(pointer: coarse)").matches;
// Phones start the history on the last year; every other screen starts on all dates.
const START_DATES = () => (PHONE ? { frame: "12" } : {});
const labels = {
  customer: "Customer",
  sku: "SKU",
  form: "Product Form",
  program_type: "Program Type",
  grade_type: "Grade Type",
  grade: "Grade",
  width: "Roll Width",
  caliper: "Caliper (pt)",
  diameter: "Roll Diameter",
  package_type: "Package Type",
};
// Product attributes are filtered in the Select SKUs table instead of separate pickers.
const fields = {
  Containerboard: [],
  Paperboard: [],
};
const INVENTORY_COLUMN = {
  key: "inventory",
  label: "Current Inventory (tons)",
  numeric: true,
  format: (v) => Number(v).toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 2 }),
};
const SKU_TABLE_COLUMNS = {
  Containerboard: [
    { key: "grade_type", label: "Grade Type", numeric: false },
    { key: "grade", label: "Grade", numeric: false },
    { key: "width", label: "Roll Width", numeric: true },
    INVENTORY_COLUMN,
  ],
  Paperboard: [
    { key: "grade", label: "Grade", numeric: false },
    { key: "caliper", label: "Caliper (pt)", numeric: true },
    { key: "width", label: "Roll Width", numeric: true },
    { key: "diameter", label: "Roll Diameter", numeric: true },
    INVENTORY_COLUMN,
  ],
};
const columnText = (col, v) => (col.format ? col.format(v) : String(v));
let SKU_COLUMNS = SKU_TABLE_COLUMNS.Containerboard;
const measureLabels = {
  // Both families use the same names so the two views read the same way.
  // Release orders are the customer pulling stock out of the warehouse (Containerboard direct
  // shipments, Paperboard Y47); replenishment orders restock the warehouse from the mill.
  Containerboard: {
    release: "Release Orders (tons)",
    replenishment: "Replenishment Orders (tons)",
    inventory: "Inventory Level (tons)",
  },
  Paperboard: {
    release: "Release Orders (tons)",
    replenishment: "Replenishment Orders (tons)",
    inventory: "Inventory Level (tons)",
  },
};
const textNode = (tag, txt, cls) => {
  const n = document.createElement(tag);
  if (txt != null) n.textContent = txt;
  if (cls) n.className = cls;
  return n;
};
// Display rounding: tons to the whole ton, dollar totals to the nearest $100, per-ton
// rates to the nearest $1. "|| 0" turns a rounded -0 into 0.
const roundTo = (v, step) => Math.round(v / step) * step || 0;
const fmt = (v, unit = "") => {
  if (v == null) return "N/A";
  if (unit === " tons" || unit === "")
    return roundTo(v, 1).toLocaleString("en-US", { maximumFractionDigits: 0 }) + unit;
  // A percentage too small to show at one decimal reads "<0.1%" rather than "0%".
  if (unit === "%" && v >= 0 && v < 0.1) return "<0.1%";
  return Charts.num(v, 2) + unit;
};
const money = (v, step) =>
  v == null
    ? "N/A"
    : roundTo(v, step).toLocaleString("en-US", {
        style: "currency",
        currency: "USD",
        minimumFractionDigits: 0,
        maximumFractionDigits: 0,
      }).replace("$", "$ ");
const dollars = (v) => money(v, 100);
const perTon = (v) => money(v, 1);
const prettySku = (p) =>
  Object.keys(labels)
    .filter((k) => !["customer", "sku", "form", "program_type", "grade_type"].includes(k) && p[k])
    .map((k) => (k === "grade" ? p[k] : labels[k].replace(" (pt)", "") + " " + p[k]))
    .join(" - ");
const costFormatter = (v) => dollars(v);
let family = "Containerboard",
  selected = {},
  names = [],
  products = [],
  hideEmpty = true,
  result = null,
  applied = [],
  dates = START_DATES(),
  dirty = false;
let filtersVersion = 0,
  resultVersion = 0,
  activePop = null,
  loading = false,
  appliedRange = null;
let skuLabels = new Map();
// Each customer's weeks of order data, and whether it has inventory.
// Low-data customers stay selectable.
let customerFlags = {};
// A replenishment frequency of n weeks needs n plus this many weeks of order data.
let extraWeeks = 10;
const neededWeeks = () => extraWeeks + (Number($("horizon").value) || 1);
// Why a customer is low data for the Replenishment Frequency entered, or "".
function lowDataReason(name) {
  const flag = customerFlags[name];
  if (!flag) return "";
  if (flag.weeks < neededWeeks())
    return "only " + flag.weeks + (flag.weeks === 1 ? " week" : " weeks") + " of order data (" + neededWeeks() + " needed)";
  return flag.inventory ? "" : "no inventory on record";
}
// Histogram bin size and KDE bandwidth in tons, as typed; "" means the default. `key` is the
// selection they were chosen for: a new selection goes back to the defaults.
const DEFAULT_CHART_SETTINGS = { bin_size: "", bandwidth: "", key: "" };
// The selection last requested, without the inputs that leave its demand unchanged.
let demandKey = "";
// Bars at the default bin size, and at the two ends of the bin size slider.
const BARS = { normal: 10, fewest: 5, most: 20 };
let chartSettings = { ...DEFAULT_CHART_SETTINGS };
// Inventory that is not on record is unknown rather than 0. Amounts that round to 0 in the SKU
// table count as 0.
const noInventory = (p) => p.inventory !== "" && Number(p.inventory) === 0;
// SKUs selected unless chosen otherwise: those with no inventory stay listed but unchecked
// while they are hidden.
const defaultSku = (p) => !hideEmpty || !noInventory(p);
// A Set of the SKUs of these rows, or null when they are every SKU.
const checkedSet = (rows) => (rows.length === products.length ? null : new Set(rows.map((p) => p.sku)));
// Only the SKUs with no inventory change; the others keep their checkboxes.
function setHideEmpty(hide) {
  const next = copySkuState(skuState),
    chosen = new Set(chosenSkus(skuState).map((p) => p.sku));
  hideEmpty = hide;
  next.checked = checkedSet(
    products.filter((p) => (noInventory(p) ? !hide && passesSkuFilters(p, next) : chosen.has(p.sku))),
  );
  commitSkuState(next);
}
// "All ..." when the rows are every SKU, or every SKU selected by default; otherwise "".
function allSkusText(rows) {
  const all = rows.length === products.length;
  if (!rows.length || !(all || (rows.every(defaultSku) && rows.length === products.filter(defaultSku).length)))
    return "";
  return "All " + rows.length.toLocaleString("en-US") +
    (rows.length === 1 ? " SKU" : " SKUs") + (all ? "" : " with inventory");
}
// The SKU table works with text values: inventory to 0.1 ton, or 0.01 for the smallest amounts.
function inventoryText(value) {
  const tons = Number(value);
  return value == null ? "" : String(Number(tons.toFixed(tons < 0.1 ? 2 : 1)));
}
// The customer and dates the SKU table's inventory was last read for ("" = not for any dates yet).
let inventoryRange = "";
function setProducts(rows) {
  products = rows.map((p) => ({ ...p, inventory: inventoryText(p.inventory) }));
  inventoryRange = "";
  skuLabels = new Map(rows.map((p) => [p.sku, prettySku(p)]));
  // A column whose SKUs all share one value (e.g. Product Form when every SKU is a roll)
  // cannot narrow the selection, so it is hidden.
  SKU_COLUMNS = SKU_TABLE_COLUMNS[family].filter(
    (col) => col.key !== "form" || new Set(rows.map((p) => p.form)).size > 1,
  );
  // A new product list (customer or family change) starts the SKU table fresh.
  skuState = freshSkuState();
}
function selections() {
  return Object.fromEntries(Object.keys(labels).map((k) => [k, new Set()]));
}
function url(path, params) {
  const u = new URL(path, location.origin);
  for (const [key, val] of Object.entries(params)) {
    for (const v of Array.isArray(val) ? val : [val]) u.searchParams.append(key, v);
  }
  return u;
}
async function parse(r) {
  let json;
  try {
    json = await r.json();
  } catch {
    // A non-JSON reply usually means a server started before the current code. Restart it.
    throw Error(
      "The server returned an unexpected response (HTTP " +
        r.status +
        "). Restart it with python -m calculator serve and reload the page.",
    );
  }
  if (!r.ok) throw Error(json.error || "Unable to load data.");
  return json;
}
async function get(path, params) {
  return parse(await fetch(url(path, params)));
}
async function post(path, body) {
  // A customer's full SKU selection can be too long for a query string.
  return parse(
    await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }),
  );
}
function values(p, k) {
  return Array.isArray(p[k]) ? p[k] : p[k] ? [p[k]] : [];
}
function matching(except, ignoreSku = false) {
  return products.filter((p) =>
    ["sku", ...fields[family]].every(
      (k) =>
        k === except ||
        (ignoreSku && k === "sku") ||
        !selected[k].size ||
        values(p, k).some((v) => selected[k].has(v)),
    ),
  );
}
function options(k) {
  if (k === "customer") return names;
  return Array.from(
    new Set(
      matching(k, true)
        .flatMap((p) => values(p, k))
        .filter(Boolean),
    ),
  ).sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
}
// An empty selection means "All". This marker means the user unchecked every value.
const NONE = "\u0000none";
function selectedValues(k) {
  if (
    k === "customer" ||
    k === "sku" ||
    ["program_type", "form"].includes(k) ||
    !selected.sku.size ||
    selected.sku.has(NONE)
  )
    return selected[k];
  return new Set(
    matching()
      .flatMap((p) => values(p, k))
      .filter(Boolean),
  );
}
function display(k, v) {
  if (k !== "sku") return v;
  return skuLabels.get(v) || v;
}
const LIST_LIMIT = 3;
let expandedLists = new Set();
function allSelected(k, vals) {
  const all = options(k);
  const chosen = new Set(vals);
  return all.length > 1 && all.every((v) => chosen.has(v));
}
function summaryText(k, vals) {
  if (vals.includes(NONE)) return "None";
  if (!vals.length) return k === "customer" ? "Select a customer" : "All";
  if (vals.length === 1) return display(k, vals[0]);
  if (allSelected(k, vals)) return "All";
  return vals.length + " selected";
}
function renderSelectionList(trigger, k, vals) {
  trigger.parentElement.querySelector(".selected-list")?.remove();
  if (vals.length < 2 || allSelected(k, vals)) return;
  const shown = vals
    .map((v) => display(k, v))
    .sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const expanded = expandedLists.has(k);
  const box = textNode("div", null, "selected-list");
  const list = textNode("ul");
  for (const v of expanded ? shown : shown.slice(0, LIST_LIMIT)) list.append(textNode("li", v));
  box.append(list);
  if (shown.length > LIST_LIMIT) {
    const more = textNode(
      "button",
      expanded ? "Show fewer" : "Show all (" + shown.length + ")",
      "show-all",
    );
    more.type = "button";
    more.setAttribute("aria-expanded", String(expanded));
    more.onclick = () => {
      if (expanded) expandedLists.delete(k);
      else expandedLists.add(k);
      // Closing another open popup re-renders the filters, so look up the live trigger.
      const live = $(trigger.id);
      if (live) renderSelectionList(live, k, [...selectedValues(k)]);
    };
    box.append(more);
  }
  trigger.after(box);
}
function closePopup(restore = false) {
  if (activePop) {
    const { popup, trigger } = activePop;
    popup.remove();
    trigger.setAttribute("aria-expanded", "false");
    activePop = null;
    if (restore) trigger.focus();
  }
}
function clearErrors() {
  for (const id of ["filter-error", "date-error", "demand-error"]) $(id).textContent = "";
}
function changed() {
  dirty = true;
  clearErrors();
  clearTimeout(refreshTimer);
  resultVersion++;
}
// Results follow the inputs. Picker popups refresh when they close, so checking several
// values sends one request; typed inputs refresh after a short pause.
let refreshTimer;
function refresh() {
  clearTimeout(refreshTimer);
  if (!dirty || activePop || loading) return;
  apply();
}
function refreshSoon(delay = 450) {
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(refresh, delay);
}
function renderFilters() {
  closePopup();
  const container = $("selectors");
  container.replaceChildren();
  const keys = [
    "customer",
    ...fields[family].filter(
      (k) => family === "Containerboard" || matching(k, true).some((p) => values(p, k).length),
    ),
    "sku",
  ];
  for (const k of keys) {
    if (k === "sku") {
      container.append(skuTableControl());
      continue;
    }
    const group = textNode("div", null, "sel");
    const label = textNode("label", labels[k]);
    label.htmlFor = "select-" + k;
    const button = textNode("button", null, "select-trigger");
    button.type = "button";
    button.id = "select-" + k;
    button.setAttribute("aria-expanded", "false");
    const vals = [...selectedValues(k)];
    const summary = summaryText(k, vals);
    button.append(textNode("span", summary), textNode("span", "", "chev"));
    button.title = summary;
    button.disabled = loading || (k !== "customer" && !options(k).length);
    button.onclick = () => openPopup(k, group, button);
    group.append(label, button);
    container.append(group);
    renderSelectionList(button, k, vals);
  }
}
// Paperboard SKU table: every SKU stays listed. Applying a column filter checks the rows that
// pass all filters and unchecks the rest; rows can then be toggled by hand. The results
// aggregate the checked SKUs. `checked` is a Set of SKUs, or null when every SKU is checked.
// Each column filter holds a Set of allowed values; null means every value is allowed.
// Numeric columns also remember the min/max typed in their menu, for display only.
function freshSkuState() {
  // Rows start sorted by current inventory, largest first (SKUs without inventory last).
  const state = { checked: checkedSet(products.filter(defaultSku)), ranges: {}, sort: { key: "inventory", dir: -1, chosen: false } };
  for (const col of SKU_COLUMNS) state[col.key] = null;
  return state;
}
let skuState = freshSkuState();
function copySkuState(s) {
  const copy = {
    ...s,
    checked: s.checked && new Set(s.checked),
    ranges: Object.fromEntries(Object.entries(s.ranges).map(([k, r]) => [k, [...r]])),
    sort: { ...s.sort },
  };
  for (const col of SKU_COLUMNS) copy[col.key] = s[col.key] && new Set(s[col.key]);
  return copy;
}
// Rows that pass every column filter except this column's own, so each menu offers only
// values that still exist after the other columns are filtered (as Excel does).
function facetRows(s, col) {
  return products.filter((p) =>
    SKU_COLUMNS.every((c) => c === col || s[c.key] === null || s[c.key].has(p[c.key])),
  );
}
function skuChoices(col, rows) {
  const values = [...new Set(rows.map((p) => p[col.key]).filter(Boolean))];
  return col.numeric
    ? values.sort((a, b) => Number(a) - Number(b))
    : values.sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
}
function columnFiltered(s, col) {
  return s[col.key] !== null;
}
function passesSkuFilters(p, s) {
  // An unfiltered column also keeps SKUs without that value; a filtered one keeps only listed values.
  return SKU_COLUMNS.every((col) => s[col.key] === null || s[col.key].has(p[col.key]));
}
function chosenSkus(s) {
  return products.filter((p) => s.checked === null || s.checked.has(p.sku));
}
// Re-derive the checkboxes from the column filters (after a filter is applied or cleared).
function checkFilteredRows(s) {
  s.checked = checkedSet(products.filter((p) => defaultSku(p) && passesSkuFilters(p, s)));
}
function syncSelectedSku() {
  const rows = chosenSkus(skuState);
  selected.sku =
    rows.length === products.length
      ? new Set()
      : rows.length
        ? new Set(rows.map((p) => p.sku))
        : new Set([NONE]);
}
const sameChecked = (a, b) => (a === null || b === null ? a === b : a.size === b.size && [...a].every((v) => b.has(v)));
// Current inventory is the latest inventory report within the selected dates, so the SKU table is
// re-read when the customer or dates change. Checkboxes still at their defaults follow the new
// inventory (SKUs with none are unchecked while hidden); a selection someone made is kept.
async function syncInventory(start, end) {
  const key = [family, ...selected.customer, start, end].join("|");
  if (!selected.customer.size || !start || !end || start > end || key === inventoryRange) return;
  const data = await post("/api/catalog", { family, customer: [...selected.customer], start, end });
  if (key !== [family, ...selected.customer, start, end].join("|")) return;
  const defaults = (s) => checkedSet(products.filter((p) => defaultSku(p) && passesSkuFilters(p, s)));
  const wasDefault = sameChecked(skuState.checked, defaults(skuState));
  const fresh = new Map(data.products.map((p) => [p.sku, p]));
  products = products.map((p) => {
    const f = fresh.get(p.sku);
    return f ? { ...p, inventory: inventoryText(f.inventory), inventory_day: f.inventory_day } : p;
  });
  inventoryRange = key;
  if (wasDefault) skuState.checked = defaults(skuState);
  syncSelectedSku();
  renderFilters();
}
function commitSkuState(s) {
  skuState = s;
  syncSelectedSku();
  changed();
  renderFilters();
  updateDates();
}
function skuTableControl() {
  const group = textNode("div", null, "sel");
  const label = textNode("label", labels.sku);
  label.htmlFor = "select-sku";
  const button = textNode("button", "Select SKUs", "select-trigger sku-open");
  button.type = "button";
  button.id = "select-sku";
  button.disabled = loading || !products.length;
  button.onclick = openSkuDialog;
  // The same button as the one beside the dates.
  const reset = $("dates-reset").cloneNode(true);
  reset.id = "sku-reset";
  reset.title = "Reset SKU selection";
  reset.setAttribute("aria-label", reset.title);
  reset.disabled = button.disabled;
  reset.onclick = () => {
    if (loading) return;
    commitSkuState(freshSkuState());
    refresh();
    $("sku-reset").focus();
  };
  const row = textNode("div", null, "sku-row");
  row.append(button, reset);
  const rows = chosenSkus(skuState);
  const note = !products.length
    ? "Select a customer first"
    : allSkusText(rows) ||
      (rows.length ? rows.length + " of " + products.length + " SKUs selected" : "No SKUs selected");
  const hide = textNode("label", null, "check-setting sku-hide-empty"),
    hideBox = textNode("input");
  hideBox.type = "checkbox";
  hideBox.id = "sku-hide-empty";
  hideBox.checked = hideEmpty;
  hideBox.disabled = loading || !products.length;
  // A click that also closes an open popup redraws this box first, which would drop its change event.
  hideBox.onclick = () => {
    if (loading) return false;
    setHideEmpty(hideBox.checked);
    $("sku-hide-empty").focus();
    refresh();
  };
  hide.append(hideBox, "Hide SKUs with no current inventory");
  group.append(label, row, hide, textNode("div", note, "selected-list"));
  return group;
}
function openSkuDialog() {
  closePopup();
  let draft = copySkuState(skuState);
  const dialog = textNode("dialog", null, "sku-dialog sku-dialog-" + family.toLowerCase());
  dialog.setAttribute("aria-labelledby", "sku-dialog-title");
  const head = textNode("div", null, "sku-dialog-head");
  const title = textNode("h2", "Select SKUs");
  title.id = "sku-dialog-title";
  const status = textNode("p", null, "caption");
  head.append(title, textNode("p", customerText(), "caption"), status);
  const inventoryDay = products.reduce((day, p) => (p.inventory_day > day ? p.inventory_day : day), "");
  if (inventoryDay)
    head.append(textNode("p", "Inventory as of " + Charts.dateText(inventoryDay), "caption"));
  const scroll = textNode("div", null, "sku-table-scroll");
  const table = textNode("table", null, "sku-table");
  const thead = textNode("thead"),
    tbody = textNode("tbody");
  table.append(thead, tbody);
  scroll.append(table);
  const foot = textNode("div", null, "sku-dialog-foot");
  const reset = textNode("button", "Reset table", "secondary"),
    cancel = textNode("button", "Cancel", "secondary"),
    done = textNode("button", "Apply", "primary");
  for (const b of [reset, cancel, done]) b.type = "button";
  foot.append(reset, cancel, done);
  dialog.append(head, scroll, foot);
  document.body.append(dialog);

  const allBox = textNode("input");
  allBox.type = "checkbox";
  allBox.setAttribute("aria-label", "Select all SKUs");
  const headCells = {};
  function isChecked(p) {
    return draft.checked === null || draft.checked.has(p.sku);
  }
  function setChecked(rows, on) {
    if (draft.checked === null) draft.checked = new Set(products.map((p) => p.sku));
    for (const p of rows) on ? draft.checked.add(p.sku) : draft.checked.delete(p.sku);
    if (draft.checked.size === products.length) draft.checked = null;
    if (on) includeInFilters(rows);
    drawRows();
  }
  // A row checked by hand adds its values to every active column filter (widening a
  // remembered min/max to reach them), so the menus agree with the selection and the
  // next filter submit keeps the row checked.
  function includeInFilters(rows) {
    for (const col of SKU_COLUMNS) {
      const allowed = draft[col.key];
      if (allowed === null) continue;
      for (const p of rows) {
        const v = p[col.key];
        if (!v) continue;
        allowed.add(v);
        const range = draft.ranges[col.key];
        if (range) {
          range[0] = Math.min(range[0], Number(v));
          range[1] = Math.max(range[1], Number(v));
        }
      }
      // Every value of the column allowed again means the column is no longer filtered.
      if (skuChoices(col, products).every((v) => allowed.has(v))) {
        draft[col.key] = null;
        delete draft.ranges[col.key];
      }
    }
    drawHeadState();
  }
  // Checked rows are listed above unchecked rows, each group sorted by the chosen column.
  // The grouping is taken when filters are submitted or the sort changes, not on each
  // row click, so a row does not jump away from the pointer when it is toggled.
  let onTop = null;
  function regroup() {
    onTop = new Set(chosenSkus(draft).map((p) => p.sku));
  }
  function shownRows() {
    const { key, dir } = draft.sort;
    const col = SKU_COLUMNS.find((c) => c.key === key);
    const group = (p) => (onTop.has(p.sku) ? 0 : 1);
    return [...products]
      .sort((a, b) => {
        if (group(a) !== group(b)) return group(a) - group(b);
        const x = a[key],
          y = b[key];
        // Blanks sort last in either direction.
        if (!x || !y) return !x && !y ? 0 : !x ? 1 : -1;
        const order = col.numeric
          ? Number(x) - Number(y)
          : String(x).localeCompare(String(y), undefined, { numeric: true });
        return order * dir || a.sku.localeCompare(b.sku, undefined, { numeric: true });
      });
  }
  // Header state: the sort mark beside the label and a highlighted ▾ for filtered columns.
  function drawHeadState() {
    for (const col of SKU_COLUMNS) {
      const { th, mark, toggle } = headCells[col.key];
      const active = draft.sort.key === col.key;
      mark.textContent = active && draft.sort.chosen ? (draft.sort.dir > 0 ? "▲" : "▼") : "";
      mark.hidden = !active;
      if (active)
        mark.setAttribute(
          "aria-label",
          "Reverse sort of " + col.label + " (currently " +
            (draft.sort.dir > 0 ? "ascending" : "descending") + ")",
        );
      th.setAttribute("aria-sort", active ? (draft.sort.dir > 0 ? "ascending" : "descending") : "none");
      const filtered = columnFiltered(draft, col);
      toggle.classList.toggle("filtered", filtered);
      toggle.setAttribute(
        "aria-label",
        "Sort and filter " + col.label + (filtered ? " (filtered)" : ""),
      );
    }
  }
  function drawHead() {
    closeMenu();
    thead.replaceChildren();
    const row = textNode("tr"),
      corner = textNode("th");
    corner.append(allBox);
    row.append(corner);
    for (const col of SKU_COLUMNS) {
      const th = textNode("th"),
        cell = textNode("div", null, "sku-head"),
        mark = textNode("button", "", "sku-sort-mark"),
        toggle = textNode("button", null, "sku-menu-toggle");
      mark.type = "button";
      mark.title = "Reverse sort order";
      // The sort arrow flips the direction of the column it marks.
      mark.onclick = (e) => {
        e.stopPropagation();
        closeMenu();
        draft.sort = { key: col.key, dir: -draft.sort.dir };
        drawHeadState();
        regroup();
        drawRows();
      };
      toggle.type = "button";
      toggle.setAttribute("aria-haspopup", "true");
      toggle.setAttribute("aria-expanded", "false");
      toggle.append(textNode("span", "", "chev"));
      toggle.onclick = (e) => {
        e.stopPropagation();
        menu?.toggle === toggle ? closeMenu() : openMenu(col, toggle);
      };
      cell.append(textNode("span", col.label), mark, toggle);
      th.append(cell);
      row.append(th);
      headCells[col.key] = { th, mark, toggle };
    }
    thead.append(row);
    drawHeadState();
  }
  let menu = null;
  function closeMenu() {
    if (!menu) return;
    menu.box.remove();
    menu.toggle.setAttribute("aria-expanded", "false");
    menu = null;
  }
  function openMenu(col, toggle) {
    closeMenu();
    const box = textNode("div", null, "sku-menu");
    box.setAttribute("role", "dialog");
    box.setAttribute("aria-label", col.label + " sort and filter");
    const sorts = textNode("div", null, "sku-menu-sort");
    for (const [dir, text] of [
      [1, col.numeric ? "Sort smallest to largest" : "Sort A to Z"],
      [-1, col.numeric ? "Sort largest to smallest" : "Sort Z to A"],
    ]) {
      const b = textNode("button", text, "sku-menu-item");
      b.type = "button";
      if (draft.sort.key === col.key && draft.sort.dir === dir) b.classList.add("active");
      b.onclick = () => {
        draft.sort = { key: col.key, dir, chosen: true };
        closeMenu();
        drawHeadState();
        regroup();
        drawRows();
        toggle.focus();
      };
      sorts.append(b);
    }
    const clear = textNode("button", "Clear filter", "sku-menu-item sku-menu-clear");
    clear.type = "button";
    clear.disabled = !columnFiltered(draft, col);
    clear.onclick = () => {
      delete draft.ranges[col.key];
      draft[col.key] = null;
      checkFilteredRows(draft);
      closeMenu();
      drawHeadState();
      regroup();
      drawRows();
      toggle.focus();
    };
    // Filter edits stay pending in the menu until OK; Cancel, Escape or an outside press drops them.
    const actions = textNode("div", null, "sku-menu-actions");
    const ok = textNode("button", "OK", "primary"),
      cancel = textNode("button", "Cancel", "secondary");
    ok.type = cancel.type = "button";
    const setValid = (valid) => (ok.disabled = !valid);
    const filter = valueFilter(col, setValid);
    ok.onclick = () => {
      filter.commit();
      checkFilteredRows(draft);
      closeMenu();
      drawHeadState();
      regroup();
      drawRows();
      toggle.focus();
    };
    cancel.onclick = () => {
      closeMenu();
      toggle.focus();
    };
    actions.append(ok, cancel);
    box.append(sorts, clear, filter.box, actions);
    // Enter anywhere in the menu confirms, except on a button, which handles its own Enter.
    box.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.target.tagName === "BUTTON") return;
      e.preventDefault();
      if (!ok.disabled) ok.click();
    });
    dialog.append(box);
    menu = { box, toggle, col };
    toggle.setAttribute("aria-expanded", "true");
    placeMenu();
    if (!TOUCH) box.querySelector("input")?.focus();
  }
  function placeMenu() {
    // The menu is fixed-position in the dialog's top layer so the table's scroll box cannot clip it.
    const r = menu.toggle.getBoundingClientRect(),
      w = menu.box.offsetWidth,
      h = menu.box.offsetHeight;
    menu.box.style.left = Math.max(8, Math.min(r.right - w, innerWidth - w - 8)) + "px";
    menu.box.style.top =
      (r.bottom + 4 + h <= innerHeight - 8 ? r.bottom + 4 : Math.max(8, r.top - h - 4)) + "px";
  }
  // Excel-style value list. Search (and, for numeric columns, Min/Max) narrows the list as you type;
  // OK keeps only the values that are both shown and checked.
  function valueFilter(col, setValid) {
    const box = textNode("div", null, "sku-menu-filter");
    const choices = skuChoices(col, facetRows(draft, col));
    // Numeric choices are already in ascending order, so the bounds are the first and last.
    const bounds =
      col.numeric && choices.length ? [Number(choices[0]), Number(choices.at(-1))] : null;
    let inputs = [];
    if (bounds) {
      const current = draft.ranges[col.key] || bounds;
      const range = textNode("div", null, "sku-range");
      inputs = ["Min", "Max"].map((name, i) => {
        const label = textNode("label", name),
          input = textNode("input");
        input.type = "number";
        input.step = "any";
        input.value = current[i];
        input.placeholder = bounds[i];
        input.oninput = draw;
        label.append(input);
        range.append(label);
        return input;
      });
      box.append(range);
    }
    const search = textNode("input");
    search.type = "search";
    search.placeholder = "Search";
    search.setAttribute("aria-label", "Search " + col.label);
    search.oninput = draw;
    const all = textNode("label", null, "sku-menu-check sku-menu-all"),
      allBox = textNode("input");
    allBox.type = "checkbox";
    all.append(allBox, "(Select all)");
    const list = textNode("div", null, "sku-menu-list");
    let pending = draft[col.key] && new Set(draft[col.key]);
    const allowed = (v) => pending === null || pending.has(v);
    // A blank or invalid end falls back to the column's own bound.
    const range = () =>
      inputs.map((input, i) => {
        const v = input.value.trim() === "" ? NaN : Number(input.value);
        return Number.isFinite(v) ? v : bounds[i];
      });
    function visible() {
      const q = search.value.trim().toLowerCase();
      const [lo, hi] = bounds ? range() : [];
      return choices.filter(
        (v) =>
          (v.toLowerCase().includes(q) || columnText(col, v).includes(q)) && (!bounds || (Number(v) >= lo && Number(v) <= hi)),
      );
    }
    function set(values, on) {
      if (pending === null) pending = new Set(choices);
      for (const v of values) on ? pending.add(v) : pending.delete(v);
      if (choices.every((v) => pending.has(v))) pending = null;
      draw();
    }
    function draw() {
      const vs = visible();
      list.replaceChildren();
      for (const v of vs) {
        const item = textNode("label", null, "sku-menu-check"),
          b = textNode("input");
        b.type = "checkbox";
        b.checked = allowed(v);
        b.onchange = () => set([v], b.checked);
        item.append(b, columnText(col, v));
        list.append(item);
      }
      if (!vs.length) list.append(textNode("p", "No matching values", "caption"));
      const on = vs.filter(allowed).length;
      allBox.checked = vs.length > 0 && on === vs.length;
      allBox.indeterminate = on > 0 && on < vs.length;
      let rangeOk = true;
      if (bounds) {
        const [lo, hi] = range();
        rangeOk = lo <= hi;
        for (const input of inputs) input.classList.toggle("invalid", !rangeOk);
      }
      // As in Excel, OK needs at least one shown value checked.
      setValid(rangeOk && on > 0);
    }
    allBox.onchange = () => set(visible(), allBox.checked);
    box.append(search, all, list);
    if (bounds)
      box.append(textNode("p", "Available: " + columnText(col, bounds[0]) + " – " + columnText(col, bounds[1]), "caption"));
    draw();
    function commit() {
      const kept = visible().filter(allowed);
      draft[col.key] = kept.length === choices.length ? null : new Set(kept);
      if (bounds) {
        const [lo, hi] = range();
        if (lo > bounds[0] || hi < bounds[1]) draft.ranges[col.key] = [lo, hi];
        else delete draft.ranges[col.key];
      }
    }
    return { box, commit };
  }
  function drawRows() {
    const rows = shownRows();
    tbody.replaceChildren();
    if (!rows.length) {
      const tr = textNode("tr"),
        td = textNode("td", "No SKUs match these filters.", "missing");
      td.colSpan = SKU_COLUMNS.length + 1;
      tr.append(td);
      tbody.append(tr);
    }
    for (const p of rows) {
      const on = isChecked(p);
      const tr = textNode("tr", null, on ? "" : "unselected"),
        pick = textNode("td"),
        box = textNode("input");
      box.type = "checkbox";
      box.checked = on;
      box.setAttribute("aria-label", "Include " + prettySku(p));
      box.onchange = () => setChecked([p], box.checked);
      pick.append(box);
      tr.append(pick);
      tr.onclick = (e) => {
        if (e.target !== box) setChecked([p], !box.checked);
      };
      for (const col of SKU_COLUMNS)
        tr.append(textNode("td", p[col.key] ? columnText(col, p[col.key]) : "—", col.numeric ? "num" : ""));
      tbody.append(tr);
    }
    const count = chosenSkus(draft).length;
    const usual = products.filter(defaultSku);
    allBox.checked = usual.length > 0 && usual.every(isChecked);
    allBox.indeterminate = count > 0 && !allBox.checked;
    status.textContent = count + " of " + products.length + " SKUs selected";
  }
  allBox.onchange = () => {
    // Selecting all leaves hidden SKUs unchecked; clearing all also clears any checked by hand.
    setChecked(allBox.checked ? products.filter(defaultSku) : products, allBox.checked);
    regroup();
    drawRows();
  };
  const onResize = () => menu && placeMenu();
  const close = () => {
    closeMenu();
    removeEventListener("resize", onResize);
    dialog.close();
    dialog.remove();
    $("select-sku")?.focus();
  };
  // Close a column menu on an outside press or when the table scrolls out from under it.
  dialog.addEventListener("pointerdown", (e) => {
    if (menu && !menu.box.contains(e.target) && !menu.toggle.contains(e.target)) closeMenu();
  });
  scroll.addEventListener("scroll", closeMenu);
  addEventListener("resize", onResize);
  reset.onclick = () => {
    draft = freshSkuState();
    drawHead();
    regroup();
    drawRows();
  };
  cancel.onclick = close;
  dialog.addEventListener("cancel", (e) => {
    e.preventDefault();
    // Escape closes an open column menu first, then the dialog.
    if (menu) {
      const toggle = menu.toggle;
      closeMenu();
      toggle.focus();
    } else close();
  });
  done.onclick = async () => {
    close();
    commitSkuState(draft);
    await apply();
  };
  drawHead();
  regroup();
  drawRows();
  dialog.showModal();
}
function openPopup(k, group, trigger) {
  if (activePop?.trigger === trigger) {
    finishPopup(true);
    return;
  }
  closePopup();
  trigger.setAttribute("aria-expanded", "true");
  const popup = textNode("div", null, "popup");
  const search = textNode("input");
  search.type = "search";
  search.placeholder = "Search " + labels[k].toLowerCase();
  search.setAttribute("aria-label", search.placeholder);
  // Only one customer can be viewed at a time.
  const isCustomer = k === "customer";
  const single = isCustomer;
  const list = textNode("div", null, "option-list"),
    all = textNode("label", null, "check-all"),
    allBox = textNode("input");
  allBox.type = "checkbox";
  all.append(allBox, "Select all shown");
  popup.append(search, ...(single ? [] : [all]), list);
  if (isCustomer)
    popup.append(
      textNode(
        "p",
        "Choose one customer. Customers with no orders are not listed. " +
          "\"Low data\" = fewer than " + neededWeeks() + " weeks of order data (Replenishment Frequency + " + extraWeeks + "), or no inventory on record.",
        "caption popup-hint",
      ),
    );
  // Anchor below the trigger, over the selected-values list if one is shown.
  popup.style.top = trigger.offsetTop + trigger.offsetHeight + "px";
  group.append(popup);
  activePop = { popup, trigger };
  let vals = options(k);
  let pointer = false;
  list.onpointerdown = () => (pointer = true);
  list.onkeydown = (e) => {
    pointer = false;
    if (single && e.key === "Enter") finishPopup(true);
  };
  function visible() {
    const q = search.value.trim().toLowerCase();
    return vals.filter((v) => display(k, v).toLowerCase().includes(q));
  }
  function updateLabel() {
    const vals = [...selectedValues(k)];
    trigger.firstChild.textContent = trigger.title = summaryText(k, vals);
    renderSelectionList(trigger, k, vals);
  }
  function setValues(items, enabled) {
    if (k !== "customer" && k !== "sku" && selected.sku.size) {
      selected[k] = selectedValues(k);
      selected.sku.clear();
    }
    // Make "All" explicit before editing so unchecking keeps every other value. Customers are
    // the exception: none is selected until one is chosen.
    if (!isCustomer && !selected[k].size) selected[k] = new Set(options(k));
    selected[k].delete(NONE);
    for (const v of items) {
      if (enabled) selected[k].add(v);
      else selected[k].delete(v);
    }
    if (!isCustomer) {
      if (!selected[k].size) selected[k].add(NONE);
      // Every value checked is "All" again, which also admits values a later filter change reveals.
      else if (options(k).every((v) => selected[k].has(v))) selected[k].clear();
    }
    changed();
    updateLabel();
    if (k === "customer") {
      // A new customer reloads its products when the popup closes, with all SKUs selected.
      selected.sku.clear();
      popup.dataset.customerChanged = "yes";
    } else {
      updateDates();
    }
    // Redrawing would take keyboard focus off the radio button just chosen.
    if (!single) draw();
  }
  function draw() {
    const vs = visible();
    let checked = selectedValues(k);
    if (!isCustomer && !checked.size) checked = new Set(vals);
    allBox.checked = vs.length > 0 && vs.every((v) => checked.has(v));
    allBox.indeterminate = !allBox.checked && vs.some((v) => checked.has(v));
    list.replaceChildren();
    if (!vs.length) {
      list.append(textNode("p", "No matching values", "caption"));
      return;
    }
    for (const v of vs) {
      const item = textNode("label"),
        box = textNode("input");
      box.type = single ? "radio" : "checkbox";
      if (single) box.name = "select-" + k + "-choice";
      box.checked = checked.has(v);
      box.onchange = () => {
        if (!single) return setValues([v], box.checked);
        selected[k].clear();
        setValues([v], true);
        // A click picks and closes; arrow keys move through the list until Enter or Done.
        if (pointer) finishPopup(true);
      };
      item.append(box, display(k, v));
      const reason = isCustomer ? lowDataReason(v) : "";
      if (reason) {
        const flag = textNode("span", "Low data", "low-data-badge");
        flag.title = reason;
        item.title = v + ": " + reason;
        item.append(flag);
      }
      list.append(item);
    }
  }
  allBox.onchange = () => setValues(visible(), allBox.checked);
  search.oninput = draw;
  const done = textNode("button", "Done", "primary");
  done.type = "button";
  done.style.marginTop = "8px";
  done.onclick = () => finishPopup(true);
  popup.append(done);
  draw();
  if (!TOUCH) search.focus();
}
async function finishPopup(restore = false) {
  if (!activePop) return;
  const triggerId = activePop.trigger.id,
    needs = activePop.popup.dataset.customerChanged === "yes";
  closePopup();
  if (needs) await loadCustomers();
  else {
    renderFilters();
    updateDates();
  }
  if (restore) $(triggerId)?.focus();
  refresh();
}
document.addEventListener(
  "click",
  async (e) => {
    if (!activePop || activePop.popup.parentElement.contains(e.target)) return;
    const next = e.target.closest(".select-trigger");
    if (next) {
      e.stopPropagation();
      const id = next.id;
      await finishPopup();
      const refreshed = $(id);
      if (refreshed && !refreshed.disabled) refreshed.click();
    } else if (!e.target.closest("[data-family]")) await finishPopup();
  },
  true,
);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && activePop) {
    e.preventDefault();
    finishPopup(true);
  }
});
// Today's local date as YYYY-MM-DD. Orders dated later are not shown or analyzed.
function today() {
  const d = new Date(),
    two = (n) => String(n).padStart(2, "0");
  return d.getFullYear() + "-" + two(d.getMonth() + 1) + "-" + two(d.getDate());
}
// An End Date after today becomes today. While the field is being typed in it is left alone
// (a date is briefly wrong between its month and year), and corrected after a pause, on Enter
// or on leaving. The results use the corrected date right away.
let endTimer = null;
function limitEnd(typing = endTimer !== null) {
  const now = today();
  if (!typing) {
    clearTimeout(endTimer);
    endTimer = null;
    // Greys out later days in the date picker. Setting it resets a date being typed, so it
    // is set only when the day changes.
    if ($("end").max !== now) $("start").max = $("end").max = now;
  }
  if ($("end").value <= now) return $("end").value;
  if (!typing) $("end").value = now;
  return now;
}
// The first and last dates with data for the current customer and SKUs, up to today.
function fullDates() {
  let lo = "",
    hi = "";
  for (const p of matching()) {
    if (!lo || p.first_day < lo) lo = p.first_day;
    if (p.last_day > hi) hi = p.last_day;
  }
  return [lo, hi > today() ? today() : hi];
}
// The dates of a time frame button: the last `months` of the data, or all of it.
function frameDates(months) {
  const [lo, hi] = fullDates();
  if (months === "all" || !hi) return [lo, hi];
  const [y, m, d] = hi.split("-").map(Number);
  // Month lengths differ: three months before May 31 is the last day of February.
  const lastDay = new Date(Date.UTC(y, m - Number(months), 0)).getUTCDate();
  const start = new Date(Date.UTC(y, m - 1 - Number(months), Math.min(d, lastDay))).toISOString().slice(0, 10);
  return [start < lo ? lo : start, hi];
}
// Dates the user chose stay; otherwise they follow the data, or the time frame button picked.
function updateDates() {
  const [lo, hi] = frameDates(dates.frame || "all");
  if (!dates.start) $("start").value = lo;
  if (!dates.end) $("end").value = hi;
  limitEnd(false);
  markFrame();
}
// Press the time frame button that matches the dates.
function markFrame() {
  const same = (frame) => frameDates(frame).join() === $("start").value + "," + $("end").value;
  const buttons = [...document.querySelectorAll("[data-frame]")].map((b) => b.dataset.frame);
  const frame = dates.frame || (same("all") ? "all" : buttons.find(same));
  for (const b of document.querySelectorAll("[data-frame]"))
    b.setAttribute("aria-pressed", String(b.dataset.frame === frame));
}
// Change both dates and update every result: `next` is { frame }, or { start, end } as chosen.
function chooseDates(next) {
  const before = $("start").value + $("end").value;
  dates = next.frame ? { frame: next.frame === "all" ? "" : next.frame } : { start: true, end: true };
  if (next.start) {
    $("start").value = next.start;
    $("end").value = next.end;
  }
  updateDates();
  if ($("start").value + $("end").value === before && !dirty) return;
  changed();
  refresh();
}
async function loadCustomers() {
  const version = ++filtersVersion;
  loading = true;
  try {
    const data = await post("/api/catalog", { family, customer: [...selected.customer] });
    if (version !== filtersVersion) return;
    setProducts(data.products);
    names = data.customers;
    customerFlags = data.flags || {};
    extraWeeks = data.extra_weeks || extraWeeks;
    // Drop stale values after the upstream customer universe changes.
    for (const k of ["sku", ...fields[family]])
      selected[k] = new Set(
        [...selected[k]].filter((v) => products.some((p) => values(p, k).includes(v))),
      );
    if (!matching().length) for (const k of ["sku", ...fields[family]]) selected[k].clear();
    syncSelectedSku();
    updateDates();
  } catch (e) {
    if (version === filtersVersion) $("filter-error").textContent = e.message;
  } finally {
    if (version === filtersVersion) {
      loading = false;
      renderFilters();
    }
  }
}
function customerText() {
  return [...selected.customer][0] || "";
}
// Workspace header: the account, segment and SKU scope in one compact bar.
// Sidebar list of the SKUs the results cover, largest stock first.
function renderSkuScope(rows) {
  const box = $("sku-scope");
  box.hidden = !rows.length;
  if (box.hidden) return;
  $("sku-scope-count").textContent = rows.length.toLocaleString("en-US");
  const search = $("sku-scope-search");
  search.hidden = rows.length <= 10;
  const list = $("sku-scope-list");
  const tons = (p) => (p.inventory === "" || p.inventory == null ? null : Number(p.inventory));
  const sorted = [...rows].sort(
    (a, b) => (tons(b) ?? -1) - (tons(a) ?? -1) || prettySku(a).localeCompare(prettySku(b), undefined, { numeric: true }),
  );
  const draw = () => {
    const q = search.value.trim().toLowerCase();
    list.replaceChildren();
    const shown = sorted.filter((p) => !q || prettySku(p).toLowerCase().includes(q));
    for (const p of shown) {
      const item = textNode("li");
      item.title = prettySku(p);
      item.append(textNode("span", prettySku(p), "sku-scope-name"),
        textNode("span", tons(p) == null ? "—" : fmt(tons(p), " tons"), "sku-scope-tons mono"));
      list.append(item);
    }
    if (!shown.length) list.append(textNode("li", "No SKUs match.", "sku-scope-empty"));
  };
  search.oninput = draw;
  draw();
}
function showContext(rows) {
  renderSkuScope(rows);
  const ctx = $("context");
  ctx.replaceChildren();
  ctx.hidden = !rows.length;
  if (ctx.hidden) return;
  const item = (label, value, cls) => {
    const box = textNode("span", null, "ctx-item " + (cls || ""));
    box.append(textNode("span", label, "ctx-label"), textNode("span", value, "ctx-value"));
    return box;
  };
  // Eliot's wording (it knows about hidden no-inventory SKUs) inside the workspace header bar.
  const scope =
    rows.length === 1
      ? prettySku(rows[0])
      : allSkusText(rows) || rows.length.toLocaleString("en-US") + " SKUs";
  ctx.append(item("Account", customerText(), "ctx-account"), item("Segment", family), item("SKU scope", scope));
}
// What the result panels say while there is nothing to show.
function emptyMessage() {
  if (products.length && !matching().length) return "No SKUs selected.";
  return selected.customer.size ? "Loading results…" : "Select a customer to see results.";
}
function renderSources(data) {
  const host = $("sources");
  host.replaceChildren();
  if (!data) {
    host.append(textNode("p", emptyMessage()));
    return;
  }
  for (const s of data.sources)
    host.append(
      textNode(
        "p",
        measureLabels[data.family][s.measure] +
          " - " +
          s.source +
          " (" +
          s.first_day +
          " to " +
          s.last_day +
          ").",
      ),
    );
  const method =
    data.family === "Containerboard"
      ? "Customer orders are the tonnage shipped on Direct Shipment orders from warehouse vendors, grouped by confirmation week. Warehouse Replenishment orders are shown separately, credited to the customer they are reserved for. Both come from CTB Order Data, limited to customers in the inventory data. Zero-order weeks are included within verified source coverage."
      : "Customer orders are the loaded tons on Y47 release orders, grouped by sales-order creation week. Only recorded release weeks enter the distribution. Y46 manufacturing orders are shown separately. Both come from PPB Order Data (rolls only), limited to inventory-program customers; internal accounts are excluded.";
  host.append(
    textNode(
      "p",
      method +
        " Partial boundary weeks are excluded from the fit. The recommendation is the selected upper-tail cutoff of the reflected Gaussian density.",
    ),
  );
  host.append(
    textNode(
      "p",
      "Activity and inventory are summed across the " +
        (data.sku_count === 1 ? "selected SKU" : data.sku_count + " selected SKUs") +
        " for one customer. Inventory is the latest observed snapshot inside the selected range, totalled over the SKUs it records" +
        (data.inventory_skus != null ? " (" + data.inventory_skus + " with stock)" : "") +
        ". Each historical point uses the last snapshot in its week. Weekly demand is the sum across SKUs" +
          (data.horizon > 1
            ? ", and each distribution observation sums " + data.horizon + " consecutive weeks of it (weeks 1-" + data.horizon + ", then 2-" + (data.horizon + 1) + ", and so on), so Stockout Risk applies to a full replenishment period."
            : " before the distribution is fitted.") +
          " Recommended inventory is costed by scaling each SKU's position in proportion to its current tons.",
    ),
  );
  if (data.excluded_weeks)
    host.append(
      textNode(
        "p",
        data.excluded_weeks +
          " weeks omitted because release lines could not be assigned to a verified SKU.",
      ),
    );
  if (data.current_cost?.source) host.append(textNode("p", data.current_cost.source));
  if (data.observations.length) {
    const details = textNode("details"),
      sum = textNode(
        "summary",
        (data.horizon > 1 ? data.horizon + "-week replenishment period totals (" : "Weekly observations (") +
          data.observations.length +
          ")",
      );
    const table = textNode("table"),
      head = textNode("tr");
    head.append(
      textNode("th", data.horizon > 1 ? "Period starting" : "Week of"),
      textNode("th", "Demand (tons)"),
    );
    table.append(head);
    for (const [day, n] of data.observations) {
      const tr = textNode("tr");
      tr.append(textNode("td", day), textNode("td", fmt(n)));
      table.append(tr);
    }
    details.append(sum, table);
    host.append(details);
  }
}
// Cost to Serve is shown per month or per quarter; a quarter is three months.
let period = "month";
const PERIOD = {
  month: { word: "month", months: 1, weeks: 52 / 12 },
  quarter: { word: "quarter", months: 3, weeks: 13 },
};
// Plain-language explanations shown by each "?" on the result tiles (hover, focus or click).
const METRIC_HELP = {
  "Current Cost to Serve": (p) =>
    "What it costs per " + p + " to serve this customer at today's inventory level: holding (storage) + delayed cash (interest lost while unpaid stock sits) + freight (Best Freight rate × tons delivered).",
  "Recommended Cost to Serve": (p) =>
    "The same cost per " + p + " if inventory were held at the recommended level. Freight stays the same because the customer still receives the same tons.",
  "Potential Savings": (p) =>
    "Current minus recommended cost per " + p + ". Positive (green) = money saved by holding the recommended level; negative (red) = the recommendation needs more stock than today.",
  "Current Inventory": () => "Tons on hand for this customer on the latest inventory date in range.",
  "Recommended Inventory": () =>
    "The smallest stock level that covers customer orders in all but the chosen Stockout Risk share of periods.",
  "Inventory Difference": () => "Recommended minus current. Negative = you could hold less.",
  "Current Stockout Risk": () =>
    "How often past customer orders would have been larger than today's inventory.",
  "Selected Stockout Risk": () => "The risk level you chose under the demand distribution chart.",
  "Monthly Demand": () =>
    "Average tons customers pulled per month over the selected dates (weeks without orders count as zero).",
  "Inventory Used per Month": () =>
    "Monthly demand ÷ inventory on hand. 25% means about a quarter of the stock is used each month, so it lasts about 4 months. Higher = leaner stock.",
  "Used per Month at Recommended": () =>
    "The same usage rate if inventory were at the recommended level.",
};
function helpTip(text) {
  const help = textNode("button", "i", "metric-help");
  help.type = "button";
  help.setAttribute("aria-label", "About this value");
  const tip = textNode("span", text, "metric-tip");
  tip.setAttribute("role", "tooltip");
  help.append(tip);
  help.onclick = (e) => {
    e.stopPropagation();
    const open = !help.classList.contains("open");
    document.querySelectorAll(".metric-help.open").forEach((h) => h.classList.remove("open"));
    help.classList.toggle("open", open);
  };
  return help;
}
document.addEventListener("click", () =>
  document.querySelectorAll(".metric-help.open").forEach((h) => h.classList.remove("open")),
);
// opts: highlight (colored by sign), hero (larger, two columns), edge (tooltip opens leftward),
// note (a line under the value).
function metric(title, value, format, breakdown, opts = {}) {
  const { highlight, hero, edge, note, lowData, estimate, confidence } = opts;
  const box = textNode(
      "div",
      null,
      "metric" + (highlight ? " metric-highlight" : "") + (hero ? " metric-hero" : "") + (edge ? " edge" : ""),
    ),
    label = textNode("div", null, "metric-label");
  const title_ = textNode("span", title + (breakdown !== undefined || highlight ? " per " + PERIOD[period].word : ""));
  label.append(title_);
  if (METRIC_HELP[title]) label.append(helpTip(METRIC_HELP[title](PERIOD[period].word)));
  if (lowData) label.append(textNode("span", "Low data", "low-data-badge"));
  if (estimate) {
    const tag = textNode("span", "Estimate", "estimate-badge");
    tag.title = estimate;
    label.append(tag);
  }
  const strong = textNode("strong", format(value));
  box.append(label, strong);
  if (highlight && value != null) box.classList.add(value >= 0 ? "positive" : "negative");
  if (note) box.append(textNode("div", note, "metric-note"));
  if (confidence) box.append(confidenceChip(confidence.level, confidence.text));
  if (breakdown) {
    const parts = textNode("div", null, "metric-parts");
    for (const [name, v] of breakdown) parts.append(textNode("span", name + " " + dollars(v)));
    box.append(parts);
  }
  return box;
}
// Inventory usage is shown as a whole percentage.
const usePct = (v) => (v == null ? "N/A" : Math.round(v).toLocaleString("en-US") + "%");
function confidenceChip(level, text) {
  const chip = textNode("div", null, "confidence confidence-" + String(level).toLowerCase());
  chip.append(textNode("strong", level + " confidence"), textNode("span", " · " + text));
  chip.title =
    level === "High"
      ? "At least a full year of order history beyond the replenishment frequency, so every season is covered."
      : level === "Medium"
        ? "Usable, but partly estimated or based on limited history."
        : "Too little data or mostly estimated. Treat as a rough guide.";
  return chip;
}
// The stockout-loss limit is typed per displayed period; the server works per month.
function maxLossPerMonth() {
  const raw = $("max-loss").value.trim().replaceAll(",", "").replace("$", "");
  if (raw === "" || !(Number(raw) >= 0)) return null;
  return Number(raw) / PERIOD[period].months;
}
// Inline metadata: muted text with an "i" that explains it on hover, focus or click.
function meta(text, tip, level) {
  // `level` (High / Medium / Low) colours the line and adds a marker so confidence stands out.
  const box = textNode("span", null, "meta" + (level ? " conf conf-" + String(level).toLowerCase() : ""));
  if (level) box.append(textNode("span", "", "conf-mark"));
  box.append(textNode("span", text));
  if (tip) box.append(helpTip(tip));
  return box;
}
function renderCosts(data) {
  const per = PERIOD[period],
    k = per.months,
    s = data?.cts?.summary;
  const scale = (v) => (v == null ? null : v * k);
  const quality = data?.data_quality;
  const estShare = s?.estimated_share;
  const confidenceTip = (level) =>
    level === "High"
      ? "Plenty of recorded data behind this number."
      : level === "Medium"
        ? "Usable, but partly estimated or based on limited history."
        : "Too little data or mostly estimated. Treat as a rough guide.";

  // ---- Executive summary strip.
  const strip = $("exec-strip");
  strip.replaceChildren();
  const cell = (label, value, cls, ...extras) => {
    const box = textNode("div", null, "exec-cell " + (cls || ""));
    box.append(textNode("div", label, "exec-label"), textNode("div", value, "exec-value mono"));
    for (const e of extras) if (e) box.append(e);
    strip.append(box);
    return box;
  };
  const sv = scale(s?.savings_month);
  cell(
    "Recommended target",
    fmt(data?.recommended, " tons"),
    "exec-primary",
    data?.inventory != null && data?.recommended != null
      ? textNode("div", "vs " + fmt(data.inventory, " tons") + " on hand", "exec-sub mono")
      : null,
    quality && data?.recommended != null
      ? meta(
          quality.confidence + " confidence · " + quality.weeks + " weeks of history",
          // The rule for the replenishment frequency in use, e.g. 6 weeks: High 58+, Medium 16–57, Low under 16.
          "Based on weeks of order history for a " + data.horizon + "-week replenishment frequency: High = " +
            quality.high_weeks + "+ weeks (a full year beyond the replenishment frequency), Medium = " +
            quality.medium_weeks + "–" + (quality.high_weeks - 1) + " weeks, Low = under " +
            quality.medium_weeks + " weeks (also shows a Not enough data warning). This selection has " +
            quality.weeks + " weeks.",
          quality.confidence,
        )
      : null,
  );
  const savings = cell(
    "Potential savings / " + per.word,
    dollars(sv),
    sv == null ? "" : sv >= 0 ? "exec-good" : "exec-bad",
    sv == null ? null : textNode("div", sv >= 0 ? "Lower cost to serve" : "Recommendation costs more", "exec-sub"),
    s?.confidence
      ? meta(
          s.confidence + " confidence" + (estShare ? " · " + Math.round(estShare * 100) + "% estimated" : ""),
          estShare
            ? Math.round(estShare * 100) + "% of the dollars fill in missing prices, freight or inventory counts with averages. See the notes under Cost to Serve."
            : confidenceTip(s.confidence),
          s.confidence,
        )
      : null,
  );
  savings.querySelector(".exec-value").classList.add("pill-value");
  cell(
    "Stockout risk",
    data?.current_risk == null || data?.risk == null ? "N/A" : fmt(data.current_risk, "%") + " → " + fmt(data.risk, "%"),
    "",
    textNode("div", "today → at recommended level", "exec-sub"),
  );
  strip.hidden = !data;

  // ---- Ledger: current vs. recommended, one structured table instead of a grid of cards.
  const host = $("metrics");
  host.replaceChildren();
  const rate = s?.carrying_per_ton_month;
  const freight = s?.freight_per_month == null ? null : s.freight_per_month * k;
  const carry = (tons) => (tons == null || rate == null ? null : tons * rate * k);
  const total = (tons) => (carry(tons) == null ? null : carry(tons) + (freight || 0));
  const loss = (st) => stockoutPerPeriod(st);
  const now = data?.inventory,
    rec = data?.recommended;
  const rows = [
    ["Inventory", fmt(now, " tons"), fmt(rec, " tons"), now, rec, (v) => fmt(v, " tons"), false],
    ["Holding + delayed cash", dollars(carry(now)), dollars(carry(rec)), carry(now), carry(rec), dollars, true],
    ["Freight", dollars(freight), dollars(freight), freight, freight, dollars, true],
    ["Cost to serve", dollars(total(now)), dollars(total(rec)), total(now), total(rec), dollars, true, "total"],
    ["Expected stockout loss", dollars(loss(data?.current_stockout)), dollars(loss(data?.recommended_stockout)),
      loss(data?.current_stockout), loss(data?.recommended_stockout), dollars, true],
    ["Stockout risk", fmt(data?.current_risk, "%"), fmt(data?.risk, "%"), data?.current_risk, data?.risk, (v) => fmt(v, "%"), false],
    ["Inventory used per month", usePct(data?.current_use), usePct(data?.recommended_use), data?.current_use,
      data?.recommended_use, usePct, false],
  ];
  const table = textNode("table", null, "ledger");
  const head = textNode("tr");
  for (const h of ["", "Current", "Recommended", "Change"]) head.append(textNode("th", h));
  const thead = textNode("thead");
  thead.append(head);
  const body = textNode("tbody");
  for (const [label, a, b, va, vb, f, money, cls] of rows) {
    const tr = textNode("tr", null, cls || "");
    const name = textNode("td", null, "ledger-label");
    name.append(label + (money ? " / " + per.word : ""));
    if (label === "Freight" && s?.freight_rate != null)
      name.append(meta(perTon(s.freight_rate) + "/tons", "Best Freight rate per ton delivered, weighted by where this customer's freight actually ships."));
    if (label === "Holding + delayed cash" && rate != null)
      name.append(meta(perTon(rate) + "/tons/month", "Average holding + delayed cash per ton per month over the selected dates."));
    const diff = va == null || vb == null ? null : vb - va;
    // A change that rounds to nothing reads as "—", not "+$0".
    const shown = diff == null ? "" : f(Math.abs(diff)).replace("$ ", "$");
    const zero = diff != null && /^[^1-9]*$/.test(shown);
    const change = textNode("td", diff == null ? "" : zero ? "—" : (diff > 0 ? "+" : "−") + shown, "mono num");
    if (money && diff && !zero) change.classList.add(diff < 0 ? "delta-good" : "delta-bad");
    tr.append(name, textNode("td", a, "mono num"), textNode("td", b, "mono num rec-col"), change);
    body.append(tr);
  }
  table.append(thead, body);
  if (data) host.append(table);
  else host.append(textNode("p", emptyMessage(), "empty-line"));

  $("as-of").textContent = s?.carrying_per_ton_month != null
    ? "Holding + delayed cash average " + perTon(s.carrying_per_ton_month) + " per ton per month" +
      (s.freight_rate != null ? "; freight " + perTon(s.freight_rate) + " per ton delivered" : "")
    : data ? "No inventory on record in the selected dates" : "";
  const notes = $("cost-notes");
  notes.replaceChildren();
  for (const n of data?.cts?.notes || []) {
    const item = textNode("li");
    if (n.startsWith("ESTIMATE:")) {
      item.className = "estimate-note";
      item.append(textNode("span", "Estimate", "est-tag"), " " + n.slice(9).trim());
    } else item.textContent = n;
    notes.append(item);
  }
  $("scenario-carry-head").textContent = "Holding + Delayed Cash per " + per.word;
  $("scenario-cost-head").textContent = "Cost to Serve per " + per.word;
  $("stockout-head").textContent = "Expected Stockout Loss per " + per.word;
  $("max-loss-unit").textContent = "per " + per.word;
  for (const b of document.querySelectorAll("[data-period]"))
    b.setAttribute("aria-pressed", String(b.dataset.period === period));
}
// ---- SKU breakdown popup. The recommendation is for the whole selection, so it is split across
// SKUs by each SKU's share of release tons in the demand weeks. Costs use the same per-ton rate
// and freight as the Cost to Serve panel (freight split by delivered tons), so the totals match it.
function breakdownRows(data) {
  const s = data?.cts?.summary,
    k = PERIOD[period].months;
  const items = data?.sku_breakdown || [];
  const rate = s?.carrying_per_ton_month;
  const freight = s?.freight_per_month == null ? null : s.freight_per_month * k;
  const demandTotal = items.reduce((a, r) => a + r.demand_tons, 0);
  const deliveredTotal = items.reduce((a, r) => a + r.delivered_tons, 0);
  const rec = data?.recommended;
  const cost = (tons, share) => (tons == null || rate == null ? null : tons * rate * k + (freight || 0) * share);
  const rows = items.map((r) => {
    const share = deliveredTotal ? r.delivered_tons / deliveredTotal : 1 / items.length;
    const target = rec == null || !demandTotal ? null : (rec * r.demand_tons) / demandTotal;
    return {
      label: prettySku(r),
      current: data.inventory == null ? null : r.current,
      recommended: target,
      currentCost: cost(data.inventory == null ? null : r.current, share),
      recommendedCost: cost(target, share),
    };
  });
  // Totals are computed exactly as the Cost to Serve ledger computes them.
  const totalCost = (tons) => (tons == null || rate == null ? null : tons * rate * k + (freight || 0));
  const totals = {
    label: "All selected SKUs (" + rows.length + ")",
    current: data?.inventory,
    recommended: rec,
    currentCost: totalCost(data?.inventory),
    recommendedCost: totalCost(rec),
  };
  return { rows, totals };
}
// Columns: current, recommended and change, each an inventory / cost-to-serve pair. `pair`
// marks the first column of a pair, which gets a dividing line on its left.
const BREAKDOWN_COLUMNS = [
  { key: "label", title: "SKU", text: true },
  { key: "current", title: "Current Inventory", tons: true, pair: true },
  { key: "currentCost", title: "Current Cost to Serve", money: true },
  { key: "recommended", title: "Recommended Inventory", tons: true, pair: true, rec: true },
  { key: "recommendedCost", title: "Recommended Cost to Serve", money: true, rec: true },
  { key: "change", title: "Change in Inventory", tons: true, pair: true, delta: true, firstDir: 1 },
  { key: "changeCost", title: "Change in Cost to Serve", money: true, delta: true, firstDir: 1 },
];
// The popup's sort; reset each time it opens. Clicking a column title sorts by it descending
// (the two change columns: ascending, largest reduction first), and clicking it again reverses.
let breakdownSort = { key: "change", dir: 1 };
function withChanges(r) {
  return {
    ...r,
    change: r.current == null || r.recommended == null ? null : r.recommended - r.current,
    changeCost: r.currentCost == null || r.recommendedCost == null ? null : r.recommendedCost - r.currentCost,
  };
}
function breakdownCell(col, r, cell, dollarsFmt) {
  const v = r[col.key];
  if (col.text) return textNode(cell, v, "ledger-label");
  const f = col.tons ? (x) => fmt(x, " tons") : dollarsFmt;
  let text,
    cls = "mono num";
  if (col.delta) {
    const shown = v == null ? "" : f(Math.abs(v)).replace("$ ", "$");
    const zero = v != null && /^[^1-9]*$/.test(shown);
    text = v == null ? "N/A" : zero ? "—" : (v > 0 ? "+" : "−") + shown;
    if (col.money && v && !zero) cls += v < 0 ? " delta-good" : " delta-bad";
  } else text = f(v);
  if (col.rec) cls += " rec-col";
  if (col.pair) cls += " pair-start";
  return textNode(cell, text, cls);
}
function renderBreakdown(data) {
  $("breakdown-open").disabled = !data?.sku_breakdown?.length;
  const dialog = $("breakdown-dialog");
  if (!dialog.open) return;
  if (!data?.sku_breakdown?.length) return dialog.close();
  const per = PERIOD[period];
  const { rows: all, totals } = breakdownRows(data);
  const rows = all.map(withChanges);
  const { key, dir } = breakdownSort;
  const sortCol = BREAKDOWN_COLUMNS.find((c) => c.key === key);
  rows.sort((a, b) =>
    sortCol.text
      ? dir * a.label.localeCompare(b.label, undefined, { numeric: true })
      : a[key] == null
        ? 1
        : b[key] == null
          ? -1
          : dir * (a[key] - b[key]) || a.label.localeCompare(b.label),
  );
  const head = textNode("tr");
  for (const c of BREAKDOWN_COLUMNS) {
    const th = textNode("th", null, c.pair ? "pair-start" : "");
    const button = textNode("button", null, "breakdown-sort");
    button.type = "button";
    button.append(textNode("span", c.title + (c.money ? " / " + per.word : "")));
    if (key === c.key) {
      button.append(textNode("span", dir > 0 ? "▲" : "▼", "sort-mark"));
      th.setAttribute("aria-sort", dir > 0 ? "ascending" : "descending");
    }
    button.onclick = () => {
      breakdownSort = { key: c.key, dir: key === c.key ? -dir : c.firstDir || -1 };
      renderBreakdown(result);
    };
    th.append(button);
    head.append(th);
  }
  // The totals line covers every selected SKU, so it matches the Cost to Serve panel.
  const total = textNode("tr", null, "total breakdown-total");
  for (const c of BREAKDOWN_COLUMNS) total.append(breakdownCell(c, withChanges(totals), "th", dollars));
  $("breakdown-head").replaceChildren(head, total);
  $("breakdown-body").replaceChildren(
    ...rows.map((r) => {
      const tr = textNode("tr");
      for (const c of BREAKDOWN_COLUMNS) tr.append(breakdownCell(c, r, "td", (v) => money(v, 1)));
      return tr;
    }),
  );
  $("breakdown-caption").textContent =
    (data.customer || "Selected customers") +
    (data.inventory_day ? " · inventory on " + Charts.dateText(data.inventory_day) : "");
  // The settings behind the recommendation, shown prominently.
  const chip = (label, value) => {
    const box = textNode("span", null, "breakdown-chip");
    box.append(textNode("span", label, "chip-label"), textNode("strong", value, "chip-value"));
    return box;
  };
  $("breakdown-settings").replaceChildren(
    chip("Stockout Risk", fmt(data.risk, "%")),
    chip("Replenishment Frequency", data.horizon + (data.horizon === 1 ? " week" : " weeks")),
  );
  $("breakdown-note").textContent =
    "The recommendation covers the whole selection; each SKU's share follows its share of release tons in the demand periods. " +
    "Cost to Serve uses the selection's average holding + delayed cash per ton, plus freight split by each SKU's delivered tons, " +
    "so the totals line matches the Cost to Serve panel. " +
    "SKU rows are rounded to the dollar, totals to $100 as in the panel. Click a column title to sort; click it again to reverse.";
}
$("breakdown-open").onclick = () => {
  breakdownSort = { key: "change", dir: 1 };
  $("breakdown-dialog").showModal();
  renderBreakdown(result);
};
$("breakdown-close").onclick = () => $("breakdown-dialog").close();
// Weekly (or per replenishment period) stockout loss converted to the selected month or quarter.
function stockoutPerPeriod(stockout) {
  if (stockout?.expected_loss == null) return null;
  return (stockout.expected_loss / (stockout.weeks || 1)) * PERIOD[period].weeks;
}
// Display-only chart options from the settings gear (no new calculation needed).
const chartView = { showCurve: true };
// The smallest and largest observation (from 0 if all are equal).
function demandRange(demand) {
  const low = Math.min(...demand),
    high = Math.max(...demand);
  return [low < high ? low : 0, high];
}
function binSizeFor(demand, bars) {
  const [low, high] = demandRange(demand);
  return (high - low) / bars;
}
// Group demand into bars of the chosen size, starting at the smallest observation.
function withBars(data) {
  const demand = data?.chart?.demand;
  if (!demand?.length) return data;
  const [low, high] = demandRange(demand);
  let width = Number(chartSettings.bin_size) || binSizeFor(demand, BARS.normal);
  // A very small size is widened so the chart stays a readable number of bars.
  width = Math.max(width, (high - low) / 1000);
  let n = Math.max(1, Math.round((high - low) / width));
  // Sizes are rounded for the box; when the bars fit the range apart from that, fit it exactly.
  if (Math.abs((high - low) / width - n) < 0.02) width = (high - low) / n;
  else n = Math.ceil((high - low) / width);
  const counts = Array(n).fill(0);
  for (const v of demand) counts[Math.min(n - 1, Math.max(0, Math.floor((v - low) / width)))]++;
  const bins = counts.map((c, i) => [low + i * width, low + (i + 1) * width, c, c / (demand.length * width)]);
  return { ...data, chart: { ...data.chart, bins, bin_size: width } };
}
function visual(data, message) {
  const fam = data?.family || family;
  Charts.history(data, measureLabels[fam], message);
  Charts.distribution(withBars(data), message, chartView);
}
let dismissedBanner = "";
$("data-banner-close").onclick = () => {
  dismissedBanner = $("data-banner-text").textContent;
  $("data-banner").hidden = true;
};
function render(data) {
  result = data;
  const msg = data ? undefined : emptyMessage();
  $("history-caption").textContent = data
    ? Charts.dateText(data.start) + " – " + Charts.dateText(data.end) + ""
    : "Select a date range";
  $("segment-label").textContent = data ? data.horizon + "-week replenishment frequency" : "";
  const notes = [];
  if (data?.excluded_weeks) notes.push(data.excluded_weeks + " weeks omitted for unresolved release items.");
  const custom = [];
  if (chartSettings.bin_size) custom.push(chartSettings.bin_size + "-ton bins");
  if (chartSettings.bandwidth) custom.push(chartSettings.bandwidth + "-ton smoothing");
  if (data?.chart && custom.length) notes.push("Custom settings: " + custom.join(", ") + ".");
  $("demand-note").textContent = notes.join(" ");
  // Fewer than the minimum observations: say so above the results and above the demand chart.
  const quality = data?.data_quality;
  const lowData = quality ? !quality.enough : false;
  const qualityMessage = [lowData ? quality.message : "", ...(quality?.warnings || [])].filter(Boolean).join(" ");
  // Data-quality warnings appear once, in the banner at the top, until dismissed.
  $("data-banner-text").textContent = qualityMessage;
  $("data-banner").hidden = !qualityMessage || dismissedBanner === qualityMessage;
  $("demand-warning").hidden = true;
  visual(data, msg);
  renderCosts(data);
  renderBreakdown(data);
  const assumptions = data?.recommended_stockout;
  $("stockout-tooltip").textContent = assumptions
    ? "Average unmet tons per " + (assumptions.weeks > 1 ? assumptions.weeks + "-week replenishment period" : "week") +
      " × " + perTon(assumptions.loss_per_ton) + " lost profit/ton, converted to a " + PERIOD[period].word +
      " (" + Charts.num(PERIOD[period].weeks, 2) + " weeks).\n" +
      perTon(assumptions.sales_value_per_ton) + " sales/ton × " + fmt(assumptions.profit_margin * 100, "%") + " margin."
    : "Average weekly unmet tons × lost profit per ton. Select historical demand to see the rates.";
  const body = $("scenario-body");
  body.replaceChildren();
  if (!data?.scenarios.length) {
    const tr = textNode("tr"),
      td = textNode("td", data ? data.reason : msg, "missing");
    td.colSpan = 7;
    td.style.whiteSpace = "normal";
    tr.append(td);
    body.append(tr);
  }
  const k = PERIOD[period].months;
  const per = (v) => (v == null ? null : v * k);
  const heads = [...document.querySelectorAll(".scenario-panel thead th")].map((th) => th.textContent.trim());
  for (const row of data?.scenarios || []) {
    const tr = textNode("tr");
    if (row.recommended) tr.className = "recommended";
    if (row.tons == null) {
      const gap = textNode("td", row.reason, "missing");
      gap.colSpan = 6;
      gap.style.whiteSpace = "normal";
      tr.append(textNode("td", row.label), gap);
      body.append(tr);
      continue;
    }
    const cells = [
      [row.label],
      [fmt(row.tons, " tons")],
      [usePct(row.use)],
      [dollars(per(row.carrying_month)), row.carrying_month == null ? "missing" : ""],
      [dollars(per(row.cost_month)), row.cost_month == null ? "missing" : ""],
      [fmt(row.risk, "%")],
      [dollars(per(row.stockout_month))],
    ];
    for (const [i, [text, cls]] of cells.entries()) {
      const td = textNode("td", text, cls || "");
      td.dataset.label = heads[i] || "";   // phones show each scenario as a card of "label: value" rows
      tr.append(td);
    }
    body.append(tr);
  }
  renderSources(data);
}
async function showSelection(rows) {
  const version = ++resultVersion;
  showContext(rows);
  $("notice").textContent = "Loading results…";
  const { start, end, horizon } = appliedRange;
  demandKey = JSON.stringify([family, [...selected.customer], rows.map((p) => p.sku), start, end, horizon]);
  if (chartSettings.key !== demandKey) chartSettings = { ...DEFAULT_CHART_SETTINGS };
  try {
    const limit = maxLossPerMonth();
    const data = await post("/api/analysis", {
      family,
      customer: [...selected.customer],
      // Every SKU selected is sent as an empty list, which the server reads as "all".
      sku: rows.length === products.length ? [] : rows.map((p) => p.sku),
      ...appliedRange,
      bandwidth: chartSettings.bandwidth,
      max_loss: limit == null ? "" : String(limit),
    });
    if (version !== resultVersion) return;
    render(data);
    $("notice").textContent = "";
  } catch (e) {
    if (version === resultVersion) {
      render(null);
      $("notice").textContent = e.message;
    }
  }
}
async function apply() {
  clearTimeout(refreshTimer);
  if (loading) return;
  clearErrors();
  if (!selected.customer.size) {
    // Nothing is analyzed until a customer is chosen.
    resultVersion++;
    dirty = false;
    applied = [];
    appliedRange = null;
    showContext([]);
    render(null);
    $("notice").textContent = "";
    return;
  }
  const risk = $("risk").value.trim(),
    horizon = $("horizon").value.trim(),
    start = $("start").value,
    end = limitEnd();
  try {
    await syncInventory(start, end);
  } catch (e) {
    $("filter-error").textContent = e.message;
    return;
  }
  const rows = matching();
  if (hideEmpty && !rows.length && products.length && products.every(noInventory)) {
    // No SKU is selected by default, so the previous selection's results no longer apply.
    resultVersion++;
    dirty = false;
    applied = [];
    appliedRange = null;
    showContext([]);
    render(null);
    $("notice").textContent = "";
    $("filter-error").textContent =
      "This customer has no SKUs with current inventory. Uncheck \"Hide SKUs with no current inventory\" to include them.";
    return;
  }
  const error = rows.length ? "" : "No valid SKU matches these filters.";
  const dateError = !rows.length
      ? ""
      : !start || !end || start > end
        ? "Enter a valid start and end date."
        : "";
  // Stockout Risk and Replenishment Frequency sit under the demand chart, so their errors show there.
  const demandError = !/^([0-9]+(\.[0-9]*)?|\.[0-9]+)$/.test(risk) || !(Number(risk) > 0 && Number(risk) < 100)
    ? "Stockout Risk must be greater than 0 and less than 100%."
    : !/^[0-9]+$/.test(horizon) || !(Number(horizon) >= 1 && Number(horizon) <= 52)
      ? "Replenishment Frequency must be a whole number of weeks from 1 to 52."
      : "";
  if (error || dateError || demandError) {
    $("filter-error").textContent = error;
    $("date-error").textContent = dateError;
    $("demand-error").textContent = demandError;
    return;
  }
  dirty = false;
  applied = rows;
  appliedRange = { start, end, risk, horizon };
  await showSelection(rows);
}
// Each product family keeps its own filters while the other family is shown, so switching
// back restores the customer, SKU table, dates and Stockout Risk the user left there.
const savedFilters = {};
function saveFilters() {
  savedFilters[family] = {
    selected,
    skuState,
    products,
    hideEmpty,
    names,
    flags: customerFlags,
    dates,
    complete: !loading && names.length > 0,
    start: $("start").value,
    end: $("end").value,
    risk: $("risk").value,
    horizon: $("horizon").value,
    chartSettings,
  };
}
async function changeFamily(f) {
  family = f;
  const version = ++filtersVersion;
  resultVersion++;
  closePopup();
  const saved = savedFilters[f];
  delete savedFilters[f];
  selected = saved ? saved.selected : selections();
  names = [];
  hideEmpty = saved ? saved.hideEmpty : true;
  setProducts([]);
  applied = [];
  dates = saved ? saved.dates : START_DATES();
  loading = true;
  dirty = false;
  $("start").value = saved ? saved.start : "";
  $("end").value = saved ? saved.end : "";
  // Default Stockout Risk: 5% (about 1 period in 20).
  $("risk").value = saved ? saved.risk : "5";
  $("horizon").value = saved ? saved.horizon : "6";
  syncSliders();
  chartSettings = saved ? saved.chartSettings : { ...DEFAULT_CHART_SETTINGS };
  closeChartSettings();
  clearErrors();
  clearTimeout(refreshTimer);
  document
    .querySelectorAll("[data-family]")
    .forEach((b) => b.setAttribute("aria-pressed", b.dataset.family === f));
  renderFilters();
  showContext([]);
  render(null);
  $("notice").textContent = "Loading selections…";
  try {
    if (saved?.complete) {
      names = saved.names;
      customerFlags = saved.flags || {};
      setProducts(saved.products);
      skuState = saved.skuState;
    } else {
      // No customer is selected by default; a half-loaded saved state reloads its customer.
      const catalog = await post("/api/catalog", { family: f, customer: [...selected.customer] });
      if (version !== filtersVersion) return;
      names = catalog.customers;
      customerFlags = catalog.flags || {};
      extraWeeks = catalog.extra_weeks || extraWeeks;
      setProducts(catalog.products);
      syncSelectedSku();
    }
    loading = false;
    renderFilters();
    updateDates();
    $("notice").textContent = "";
    // With no customer chosen this only shows the prompt to select one.
    await apply();
  } catch (e) {
    if (version === filtersVersion) {
      loading = false;
      $("notice").textContent = e.message;
    }
  }
}
document.querySelectorAll("[data-family]").forEach(
  (b) =>
    (b.onclick = () => {
      if (b.dataset.family === family) return;
      saveFilters();
      changeFamily(b.dataset.family);
    }),
);
for (const k of ["start", "end"]) {
  $(k).oninput = () => {
    // Typing one date keeps the other where a time frame button put it.
    if (dates.frame) dates = { start: true, end: true };
    dates[k] = true;
    markFrame();
    if (k === "end") {
      clearTimeout(endTimer);
      endTimer = setTimeout(() => limitEnd(false), 1500);
    }
    changed();
    refreshSoon();
  };
  // A picked or committed date updates right away.
  $(k).onchange = () => {
    if (dirty) refresh();
  };
}
$("dates-reset").onclick = () => chooseDates({ frame: "all" });
$("end").onblur = () => limitEnd(false);
$("end").onkeydown = (e) => {
  if (e.key !== "Enter") return;
  limitEnd(false);
  refresh();
};
// The sliders follow the boxes; a typed value outside a slider's range parks it at the end.
function syncSliders() {
  for (const k of ["risk", "horizon"]) {
    const value = Number($(k).value);
    if ($(k).value.trim() && Number.isFinite(value)) $(k + "-slider").value = value;
  }
}
for (const k of ["risk", "horizon"]) {
  $(k).oninput = () => {
    changed();
    syncSliders();
    refreshSoon(600);
  };
  $(k).onkeydown = (e) => {
    if (e.key === "Enter") refresh();
  };
}
$("chart-settings-head").append(
  helpTip(
    "Leave the boxes blank for the defaults. Bin size only changes how the bars are grouped. More smoothing makes the curve less bumpy and changes the recommended inventory.",
  ),
);
$("chart-settings-head").lastChild.setAttribute("aria-label", "About chart settings");
// Distribution chart settings. Blank fields use the model's defaults, which the last result reports.
function chartSettingsOpen() {
  return !$("chart-settings-popup").hidden;
}
function closeChartSettings(restore = false) {
  if (!chartSettingsOpen()) return;
  $("chart-settings-popup").hidden = true;
  $("chart-settings-head").lastChild.classList.remove("open");
  $("chart-settings").setAttribute("aria-expanded", "false");
  if (restore) $("chart-settings").focus();
}
// Four significant digits, without a thousands separator, as typed in the box.
const binText = (v) => String(Number(v.toPrecision(4)));
// The tons each slider covers, with its default, for the demand shown.
const CHART_SLIDERS = {
  // From the size giving 20 bars to the size giving 5.
  "bin-size": (chart) => {
    const size = (bars) => binSizeFor(chart.demand, bars);
    return [size(BARS.most), size(BARS.fewest), size(BARS.normal)];
  },
  // Silverman's rule estimates a suitable smoothing from the spread and number of observations.
  // The slider runs from a quarter of it (bumpy) to twice it (very smooth), covers at least
  // half to twice the default, and never goes below a quarter of the default.
  bandwidth: (chart) => {
    const d = [...chart.demand].sort((a, b) => a - b),
      mean = d.reduce((a, v) => a + v, 0) / d.length,
      sd = Math.sqrt(d.reduce((a, v) => a + (v - mean) ** 2, 0) / Math.max(1, d.length - 1)),
      at = (q) => {
        const p = q * (d.length - 1),
          i = Math.floor(p);
        return d[i] + (p - i) * ((d[i + 1] ?? d[i]) - d[i]);
      },
      spread = Math.min(sd, (at(0.75) - at(0.25)) / 1.34) || sd,
      normal = chart.default_bandwidth,
      rule = 0.9 * spread * d.length ** -0.2 || normal;
    return [Math.max(Math.min(rule / 4, normal / 2), normal / 4), Math.max(rule * 2, normal * 2), normal];
  },
};
function fitChartSlider(id) {
  const chart = result?.chart;
  const slider = $(id + "-slider");
  slider.disabled = !chart;
  const [min, max, normal] = chart ? CHART_SLIDERS[id](chart) : [];
  for (const [end, v] of [["min", min], ["max", max]])
    $(id + "-" + end).textContent = chart ? Number(binText(v)).toLocaleString("en-US") + " tons" : "";
  $(id).placeholder = chart ? "Default: " + binText(normal) : "Default";
  if (!chart) return;
  slider.min = min;
  slider.max = max;
  moveChartSlider(id);
}
// The slider follows the box; a size outside its range parks it at the end.
function moveChartSlider(id) {
  if (!result?.chart) return;
  const typed = Number($(id).value.replaceAll(",", ""));
  $(id + "-slider").value = typed > 0 ? typed : CHART_SLIDERS[id](result.chart)[2];
}
// Copy a moved slider into its box and the settings.
function takeChartSlider(id, key) {
  $(id).value = binText(Number($(id + "-slider").value));
  $(id).classList.remove("invalid");
  $("chart-settings-error").textContent = "";
  chartSettings = { ...chartSettings, [key]: $(id).value, key: demandKey };
}
for (const id of Object.keys(CHART_SLIDERS)) $(id).oninput = () => moveChartSlider(id);
// Bin size only changes how the observations are grouped, so the chart follows the slider instantly.
$("bin-size-slider").oninput = () => {
  if (!result?.chart) return;
  takeChartSlider("bin-size", "bin_size");
  render(result);
};
// Smoothing needs a new fit from the server, requested once the drag pauses or ends.
let refitTimer;
function refit() {
  clearTimeout(refitTimer);
  refitTimer = null;
  if (dirty) refresh();
  else if (applied.length) showSelection(applied);
}
$("bandwidth-slider").oninput = () => {
  if (!result?.chart) return;
  takeChartSlider("bandwidth", "bandwidth");
  clearTimeout(refitTimer);
  refitTimer = setTimeout(refit, 300);
};
$("bandwidth-slider").onchange = () => {
  if (refitTimer) refit();
};
// Show the current settings in the boxes and sliders.
function fillChartSettings() {
  for (const [id, key] of [["bin-size", "bin_size"], ["bandwidth", "bandwidth"]]) {
    const input = $(id);
    input.value = chartSettings[key];
    input.classList.remove("invalid");
    fitChartSlider(id);
  }
  $("chart-settings-error").textContent = "";
}
function openChartSettings() {
  closePopup();
  fillChartSettings();
  $("chart-settings-popup").hidden = false;
  $("chart-settings").setAttribute("aria-expanded", "true");
  $("bin-size").focus();
}
function saveChartSettings(next) {
  // Only the curve smoothing needs a new fit from the server.
  const newFit = next.bandwidth !== chartSettings.bandwidth;
  chartSettings = next;
  if (result) render(result);
  if (!newFit) return;
  // Refit the shown result with the new settings; later requests carry them too.
  if (result) refit();
}
$("chart-settings").onclick = (e) => {
  e.stopPropagation();
  chartSettingsOpen() ? closeChartSettings(true) : openChartSettings();
};
$("chart-settings-apply").onclick = () => {
  const next = { key: demandKey };
  let error = "";
  for (const [id, key, name] of [
    ["bin-size", "bin_size", "Bin size"],
    ["bandwidth", "bandwidth", "Curve smoothing"],
  ]) {
    const raw = $(id).value.trim().replaceAll(",", "");
    const bad = raw !== "" && !(/^([0-9]+(\.[0-9]*)?|\.[0-9]+)$/.test(raw) && Number(raw) > 0);
    $(id).classList.toggle("invalid", bad);
    if (bad && !error) error = name + " must be a positive number of tons, or blank for the default.";
    next[key] = raw;
  }
  $("chart-settings-error").textContent = error;
  if (error) return;
  closeChartSettings(true);
  saveChartSettings(next);
};
// Defaults apply right away; the popup stays open to show them.
$("chart-settings-reset").onclick = () => {
  saveChartSettings({ ...DEFAULT_CHART_SETTINGS });
  fillChartSettings();
};
$("chart-settings-popup").addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    e.preventDefault();
    e.stopPropagation();
    closeChartSettings(true);
  } else if (e.key === "Enter" && e.target.tagName === "INPUT") {
    e.preventDefault();
    $("chart-settings-apply").click();
  }
});
document.addEventListener("pointerdown", (e) => {
  if (chartSettingsOpen() && !e.target.closest(".chart-settings-box")) closeChartSettings();
});
document.querySelectorAll("[data-period]").forEach(
  (b) =>
    (b.onclick = () => {
      period = b.dataset.period;
      if (result) render(result);
      else {
        renderCosts(null);
        renderBreakdown(null);
      }
      // The stockout-loss limit is typed per period, so its monthly value just changed.
      if (maxLossPerMonth() != null) {
        changed();
        refresh();
      }
    }),
);
$("help-open").onclick = () => $("help-dialog").showModal();
$("glossary-open").onclick = () => $("glossary-dialog").showModal();
$("glossary-close").onclick = () => $("glossary-dialog").close();
// Glossary search hides terms (and their definitions) that do not match.
$("glossary-search").oninput = (e) => {
  const q = e.target.value.trim().toLowerCase();
  for (const dt of document.querySelectorAll("#glossary-list dt")) {
    const dd = dt.nextElementSibling;
    const hit = !q || (dt.textContent + " " + dd.textContent).toLowerCase().includes(q);
    dt.hidden = dd.hidden = !hit;
  }
};
$("help-close").onclick = () => $("help-dialog").close();
$("max-loss").oninput = () => {
  changed();
  refreshSoon(700);
};
$("max-loss").onkeydown = (e) => {
  if (e.key === "Enter") refresh();
};
$("risk-help").onclick = () => $("risk-tip").classList.toggle("open");
$("horizon-help").onclick = () => $("horizon-tip").classList.toggle("open");
let previousWidth = 0;
new ResizeObserver((entries) => {
  const w = entries[0].contentRect.width;
  if (previousWidth !== w) {
    previousWidth = w;
    visual(result, result ? undefined : emptyMessage());
  }
}).observe($("history-chart"));
changeFamily(family);

const stockoutHelp = $("stockout-help");
const stockoutTooltip = $("stockout-tooltip");
let stockoutHideTimer;
function cancelStockoutHide() {
  clearTimeout(stockoutHideTimer);
}
function hideStockoutTooltip() {
  cancelStockoutHide();
  stockoutTooltip.hidden = true;
}
function scheduleStockoutHide() {
  cancelStockoutHide();
  stockoutHideTimer = setTimeout(() => {
    if (stockoutHelp.matches(":hover") || stockoutTooltip.matches(":hover") ||
        stockoutHelp === document.activeElement || stockoutTooltip.contains(document.activeElement)) return;
    hideStockoutTooltip();
  }, 250);
}
function showStockoutTooltip() {
  cancelStockoutHide();
  stockoutTooltip.hidden = false;
  const box = stockoutHelp.getBoundingClientRect();
  const tip = stockoutTooltip.getBoundingClientRect();
  stockoutTooltip.style.left = Math.max(8, Math.min(box.right - tip.width, window.innerWidth - tip.width - 8)) + "px";
  stockoutTooltip.style.top = (box.bottom + tip.height + 8 <= window.innerHeight
    ? box.bottom + 8 : Math.max(8, box.top - tip.height - 8)) + "px";
}
stockoutHelp.addEventListener("pointerenter", showStockoutTooltip);
stockoutHelp.addEventListener("pointerleave", scheduleStockoutHide);
stockoutHelp.addEventListener("focus", showStockoutTooltip);
stockoutHelp.addEventListener("blur", scheduleStockoutHide);
stockoutHelp.addEventListener("click", showStockoutTooltip);
stockoutHelp.addEventListener("keydown", e => { if (e.key === "Escape") hideStockoutTooltip(); });
window.addEventListener("scroll", hideStockoutTooltip, true);
window.addEventListener("resize", hideStockoutTooltip);

stockoutTooltip.addEventListener("pointerenter", cancelStockoutHide);
stockoutTooltip.addEventListener("pointerleave", scheduleStockoutHide);
stockoutTooltip.addEventListener("focusin", cancelStockoutHide);
stockoutTooltip.addEventListener("focusout", scheduleStockoutHide);
stockoutTooltip.addEventListener("keydown", e => { if (e.key === "Escape") hideStockoutTooltip(); });
document.addEventListener("pointerdown", e => {
  if (!stockoutHelp.contains(e.target) && !stockoutTooltip.contains(e.target)) hideStockoutTooltip();
});

// ---------------------------------------------------------------------------------------
// Stockout Risk slider. Dragging moves the recommendation instantly from the demand curve
// the server sent (chart.cdf); releasing it asks the server for the exact figures.
const slider = $("risk-slider");

function inventoryForRisk(cdf, risk) {
  const want = 1 - risk / 100;
  for (let i = 1; i < cdf.length; i++) {
    if (cdf[i][1] >= want) {
      const [x0, y0] = cdf[i - 1],
        [x1, y1] = cdf[i];
      return y1 === y0 ? x1 : x0 + ((x1 - x0) * (want - y0)) / (y1 - y0);
    }
  }
  return cdf.at(-1)[0];
}
function previewRisk(risk) {
  const base = result;
  if (!base?.chart?.cdf || !base.chart.demand) return;
  const target = inventoryForRisk(base.chart.cdf, risk);
  const s = { ...base.cts.summary };
  const rate = s.carrying_per_ton_month;
  const lossPerTon = base.recommended_stockout?.loss_per_ton;
  const lossMonth = (tons) => {
    if (lossPerTon == null) return null;
    const d = base.chart.demand;
    const short = d.reduce((a, v) => a + Math.max(v - tons, 0), 0) / d.length;
    return ((short * lossPerTon) / base.horizon) * (52 / 12);
  };
  if (rate != null) {
    s.recommended_month = target * rate + (s.freight_per_month || 0);
    s.savings_month = base.inventory == null ? null : (base.inventory - target) * rate;
  }
  const scenarios = base.scenarios.map((row) =>
    row.kind !== "recommended"
      ? row
      : {
          ...row,
          label: "Selected Stockout Risk (" + risk + "%)",
          tons: target,
          risk,
          use: base.monthly_demand ? (100 * base.monthly_demand) / target : null,
          carrying_month: rate == null ? null : target * rate,
          cost_month: rate == null ? null : target * rate + (s.freight_per_month || 0),
          stockout_month: lossMonth(target),
        },
  );
  const chart = { ...base.chart };
  render({
    ...base,
    risk,
    recommended: target,
    difference: base.inventory == null ? null : target - base.inventory,
    recommended_use: base.monthly_demand ? (100 * base.monthly_demand) / target : null,
    demand_stats: base.demand_stats && {
      ...base.demand_stats,
      sd_above: base.demand_stats.sd ? (target - base.demand_stats.mean) / base.demand_stats.sd : null,
    },
    cts: { ...base.cts, summary: s },
    scenarios,
    chart,
  });
}
slider.oninput = () => {
  $("risk").value = slider.value;
  clearErrors();
  previewRisk(Number(slider.value));
};
slider.onchange = () => {
  $("risk").value = slider.value;
  changed();
  refresh();
};
// Replenishment Frequency slider: each length needs new totals from the server, so results follow
// once the drag pauses or ends.
const horizonSlider = $("horizon-slider");
horizonSlider.oninput = () => {
  $("horizon").value = horizonSlider.value;
  changed();
  refreshSoon(300);
};
horizonSlider.onchange = () => {
  if (dirty) refresh();
};

// ---------------------------------------------------------------------------------------
// Plain-language help on each section title.
if (PHONE) $("sku-scope").open = false;
const SECTION_HELP = {
  "historical-title":
    "Week by week: release orders, the tons customers took (blue); replenishment orders, the tons restocked into the warehouse (orange); and the inventory level (black). Click a name in the legend to hide or show it; click a line to highlight it.",
  "distribution-title":
    "Bars show how many past replenishment periods had orders of each size. The curve is the distribution estimated from them. The orange area is the share of them with orders bigger than the recommendation: that is the stockout risk. Hover a bar to see its range and how many periods fell in it.",
  "cost-title":
    "What it costs per month (or quarter) to serve from warehouse stock: storage (holding), money tied up in unpaid stock (delayed cash), and shipping (freight).",
  "scenario-title":
    "Four ways to choose a stock level, side by side: where holding cost equals stockout loss, where the stockout loss stays under your limit, your chosen risk, and today's level.",
};
for (const [id, text] of Object.entries(SECTION_HELP)) $(id)?.append(" ", helpTip(text));

// Chart display options in the settings gear apply immediately.
$("show-curve").onchange = (e) => {
  chartView.showCurve = e.target.checked;
  visual(result);
};

// ---------------------------------------------------------------------------------------
// Dragging on the history chart and the time frame buttons set the Start and End Date.
Charts.setRangeListener((range) => {
  if (!range) return chooseDates({ frame: "all" });
  // A chart's first and last weeks can reach past the dates it shows.
  const start = range.start < result.start ? result.start : range.start,
    end = range.end > result.end ? result.end : range.end;
  chooseDates({ start, end });
});
for (const b of document.querySelectorAll("[data-frame]"))
  b.onclick = () => chooseDates({ frame: b.dataset.frame });

// Help for the stockout loss limit in Scenario Comparison.
document
  .querySelector('label[for="max-loss"]')
  .append(
    " ",
    helpTip(
      "The most money you're willing to lose from running out, per month (or per quarter when Quarterly is selected). " +
        "The \"Stockout Loss < limit\" row finds the smallest inventory level whose expected lost profit stays under this amount. " +
        "Lost profit = tons short × 35% of the sales value ($350/ton Containerboard, $525/ton Paperboard).",
    ),
  );
