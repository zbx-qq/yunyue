/** API v5. Resolve columns by header. Ad IDs have a separate, serial-bound writer. */
const SPREADSHEET_ID = "YOUR_SPREADSHEET_ID";
const SHEET_NAME = "Sheet1";
const API_VERSION = "v5";
const COLUMN_HEADERS = {
  email: ["email"], email_password: ["password"], name: ["name"], proxy: ["ip"],
  status: ["status"], adsPowerId: ["adspower编号", "adspowerid"],
  completed_on: ["完成时间", "完成日期"], page_creation_result: ["page", "主页创建结果"],
  ad_account_id: ["accountid", "广告账户id", "广告账号id", "广告id"]
};
const OPTIONAL_COLUMNS = ["page_creation_result", "ad_account_id"];

function setupApiKey() {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty("API_KEY")) return;
  props.setProperty("API_KEY", Utilities.getUuid() + Utilities.getUuid());
}

function resultBase(layout) {
  const result = {apiVersion: API_VERSION, source: SPREADSHEET_ID + "/" + SHEET_NAME};
  if (layout) {
    result.columns = layout.columns;
    result.features = layout.columns.ad_account_id ? ["ad_account_id"] : [];
    if (layout.columns.page_creation_result) result.features.push("page_result");
  }
  return result;
}

function failure(code, message) {
  return Object.assign(resultBase(), {success: false, error_code: code, error: message});
}

function normalizeEmail(value) { return String(value).trim().toLowerCase(); }

function resolveLayout(sheet) {
  const width = sheet.getLastColumn();
  if (width < 1 || width > 1000) return null;
  const headers = sheet.getRange(1, 1, 1, width).getDisplayValues()[0]
    .map(value => String(value).replace(/^\uFEFF/, "").trim().toLowerCase());
  const columns = {};
  for (const field of Object.keys(COLUMN_HEADERS)) {
    const matches = [];
    headers.forEach((header, index) => { if (COLUMN_HEADERS[field].includes(header)) matches.push(index + 1); });
    if (matches.length > 1 || !matches.length && !OPTIONAL_COLUMNS.includes(field)) return null;
    columns[field] = matches.length ? matches[0] : null;
  }
  return {columns: columns, width: width, signature: JSON.stringify(headers)};
}

function sameLayout(sheet, layout) {
  const current = resolveLayout(sheet);
  return current && current.signature === layout.signature;
}

function cell(row, layout, field) {
  const column = layout.columns[field];
  return column ? String(row[column - 1] || "") : "";
}

function completionDate(value) {
  const text = String(value || "").trim();
  const match = /^([0-9]{4})-([0-9]{2})-([0-9]{2})$/.exec(text) ||
    /^([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日$/.exec(text);
  if (!match) return null;
  const year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
  if (year < 1 || year > 9999 || month < 1 || month > 12 || day < 1 || day > 31) return null;
  const check = new Date(0);
  check.setUTCFullYear(year, month - 1, day);
  check.setUTCHours(0, 0, 0, 0);
  if (check.getUTCFullYear() !== year || check.getUTCMonth() !== month - 1 || check.getUTCDate() !== day) return null;
  return String(year).padStart(4, "0") + "-" + String(month).padStart(2, "0") + "-" + String(day).padStart(2, "0");
}

function publicRow(row, number, layout) {
  const page = cell(row, layout, "page_creation_result");
  return {rowNumber: number, email: cell(row, layout, "email"), name: cell(row, layout, "name"),
    status: cell(row, layout, "status"), adsPowerId: cell(row, layout, "adsPowerId"),
    completed_on: completionDate(cell(row, layout, "completed_on")),
    page_creation_result: page === "无法创建主页" ? page : "",
    ad_account_id: cell(row, layout, "ad_account_id").trim()};
}

function listRows(sheet, data, pending, layout) {
  const last = sheet.getLastRow();
  const values = last < 2 ? [] : sheet.getRange(2, 1, last - 1, layout.width).getDisplayValues();
  if (!sameLayout(sheet, layout)) return failure("schema_changed", "Headers changed; no tasks returned");
  const counts = new Map();
  values.forEach(row => {
    const email = normalizeEmail(cell(row, layout, "email"));
    if (email) counts.set(email, (counts.get(email) || 0) + 1);
  });
  const records = [];
  for (let index = 0; index < values.length; index++) {
    const row = values[index], email = normalizeEmail(cell(row, layout, "email"));
    if (!email) continue;
    if (data.email && email !== normalizeEmail(data.email)) continue;
    if (pending && (cell(row, layout, "status") !== "NEW" || cell(row, layout, "adsPowerId").trim() !== "")) continue;
    if (pending && counts.get(email) !== 1) return failure("duplicate_email", "Candidate email is not unique");
    const item = publicRow(row, index + 2, layout);
    if (pending) {
      item.email_password = cell(row, layout, "email_password");
      item.proxy = cell(row, layout, "proxy");
    }
    records.push(item);
  }
  const limit = Math.min(Math.max(parseInt(data.limit, 10) || 20, 1), 100);
  const offset = Math.max(parseInt(data.offset, 10) || 0, 0);
  const rows = records.slice(offset, offset + limit);
  return Object.assign(resultBase(layout), {success: true, sheet: SHEET_NAME, total: records.length,
    offset: offset, limit: limit, hasMore: offset + rows.length < records.length, rows: rows});
}

// Group only adjacent owned cells; never span accountId, cookies, status or other columns.
function writeOwnedCells(sheet, rowNumber, layout, values) {
  const cells = Object.keys(values).map(field => ({column: layout.columns[field], value: values[field]}))
    .sort((left, right) => left.column - right.column);
  for (let start = 0; start < cells.length;) {
    let end = start + 1;
    while (end < cells.length && cells[end].column === cells[end - 1].column + 1) end++;
    sheet.getRange(rowNumber, cells[start].column, 1, end - start)
      .setValues([cells.slice(start, end).map(item => item.value)]);
    start = end;
  }
}

function updateRow(sheet, data) {
  if (typeof data.email !== "string" || !data.email.trim()) return failure("invalid_email", "email required");
  const updates = data.updates;
  if (!updates || typeof updates !== "object" || Array.isArray(updates) ||
      Object.keys(updates).some(key => !["adsPowerId", "completed_on", "page_creation_result"].includes(key)) ||
      !Object.prototype.hasOwnProperty.call(updates, "adsPowerId") ||
      !Object.prototype.hasOwnProperty.call(updates, "completed_on")) {
    return failure("invalid_fields", "Only account workflow result fields may be written");
  }
  const number = updates.adsPowerId;
  if (typeof number !== "string" || !/^[0-9]+$/.test(number) || !/[1-9]/.test(number)) {
    return failure("invalid_number", "Positive AdsPower serial_number required");
  }
  const completed = updates.completed_on;
  const hasPageResult = Object.prototype.hasOwnProperty.call(updates, "page_creation_result");
  if (hasPageResult && updates.page_creation_result !== "无法创建主页") return failure("invalid_page_result", "Unsupported Page result");
  if (typeof completed !== "string" || completionDate(completed) !== completed) return failure("invalid_date", "Actual completion date required");
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return failure("busy", "Busy, retry later");
  try {
    const layout = resolveLayout(sheet);
    if (!layout || hasPageResult && !layout.columns.page_creation_result) return failure("sheet_schema", "Required headers missing or duplicated");
    const last = sheet.getLastRow();
    const emails = last < 2 ? [] : sheet.getRange(2, layout.columns.email, last - 1, 1).getDisplayValues();
    const matches = [];
    emails.forEach((row, index) => { if (normalizeEmail(row[0]) === normalizeEmail(data.email)) matches.push(index + 2); });
    if (!matches.length) return failure("email_not_found", "Email not found; no changes made");
    if (matches.length !== 1) return failure("duplicate_email", "Multiple rows match; no changes made");
    const rowNumber = matches[0];
    const before = sheet.getRange(rowNumber, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(before, layout, "email")) !== normalizeEmail(data.email)) return failure("sheet_changed", "Sheet changed during lookup");
    const existing = cell(before, layout, "adsPowerId").trim();
    const existingDate = cell(before, layout, "completed_on").trim();
    const existingPage = cell(before, layout, "page_creation_result").trim();
    if (existing && existing !== number) return failure("number_conflict", "Existing number differs");
    if (existingDate && completionDate(existingDate) !== completed) return failure("date_conflict", "Existing completion date differs");
    if (hasPageResult && existingPage && existingPage !== updates.page_creation_result) return failure("page_result_conflict", "Existing Page result differs");
    if (!sameLayout(sheet, layout)) return failure("schema_changed", "Headers changed; no changes made");
    if (!existing || !existingDate || hasPageResult && !existingPage) {
      const dateValue = Utilities.parseDate(completed, sheet.getParent().getSpreadsheetTimeZone(), "yyyy-MM-dd");
      const values = {adsPowerId: number, completed_on: dateValue};
      if (hasPageResult) values.page_creation_result = updates.page_creation_result;
      sheet.getRange(rowNumber, layout.columns.completed_on, 1, 1).setNumberFormat('yyyy"年"m"月"d"日"');
      writeOwnedCells(sheet, rowNumber, layout, values);
      SpreadsheetApp.flush();
    }
    if (!sameLayout(sheet, layout)) return failure("verification_failed", "Headers changed during result delivery");
    const after = sheet.getRange(rowNumber, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(after, layout, "email")) !== normalizeEmail(data.email) ||
        cell(after, layout, "adsPowerId").trim() !== number || completionDate(cell(after, layout, "completed_on")) !== completed ||
        hasPageResult && cell(after, layout, "page_creation_result") !== updates.page_creation_result) {
      return failure("verification_failed", "Write not confirmed; retry result only");
    }
    return Object.assign(resultBase(layout), {success: true, sheet: SHEET_NAME,
      updatedFields: hasPageResult ? ["adsPowerId", "completed_on", "page_creation_result"] : ["adsPowerId", "completed_on"],
      row: publicRow(after, rowNumber, layout)});
  } finally { lock.releaseLock(); }
}

function updateAdAccountId(sheet, data) {
  if (typeof data.email !== "string" || !data.email.trim()) return failure("invalid_email", "email required");
  const id = data.ad_account_id, serial = data.expected_serial;
  if (typeof id !== "string" || !/^[1-9][0-9]{4,29}$/.test(id)) return failure("invalid_ad_id", "Ad account ID string required");
  if (typeof serial !== "string" || serial !== "" && (!/^[0-9]+$/.test(serial) || !/[1-9]/.test(serial))) return failure("invalid_number", "Expected serial must match the sheet");
  if (Object.keys(data).some(key => !["token", "action", "email", "ad_account_id", "expected_serial"].includes(key))) {
    return failure("invalid_fields", "Only ad account ID may be written");
  }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return failure("busy", "Busy, retry later");
  try {
    const layout = resolveLayout(sheet);
    if (!layout || !layout.columns.ad_account_id) return failure("sheet_schema", "Ad ID header missing or duplicated");
    const last = sheet.getLastRow();
    const emails = last < 2 ? [] : sheet.getRange(2, layout.columns.email, last - 1, 1).getDisplayValues();
    const matches = [];
    emails.forEach((row, index) => {if (normalizeEmail(row[0]) === normalizeEmail(data.email)) matches.push(index + 2);});
    if (!matches.length) return failure("email_not_found", "Email not found");
    if (matches.length !== 1) return failure("duplicate_email", "Multiple matching rows");
    const number = matches[0], before = sheet.getRange(number, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(before, layout, "email")) !== normalizeEmail(data.email)) return failure("sheet_changed", "Email changed");
    if (cell(before, layout, "adsPowerId").trim() !== serial) return failure("number_conflict", "Environment serial differs");
    const existing = cell(before, layout, "ad_account_id").trim();
    if (existing && existing !== id) return failure("ad_id_conflict", "Existing ad ID differs");
    if (!sameLayout(sheet, layout)) return failure("schema_changed", "Headers changed");
    if (!existing) {
      const target = sheet.getRange(number, layout.columns.ad_account_id, 1, 1);
      target.setNumberFormat("@");
      target.setValues([[id]]);
      SpreadsheetApp.flush();
    }
    if (!sameLayout(sheet, layout)) return failure("verification_failed", "Headers changed");
    const after = sheet.getRange(number, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(after, layout, "email")) !== normalizeEmail(data.email) ||
        cell(after, layout, "adsPowerId").trim() !== serial || cell(after, layout, "ad_account_id").trim() !== id) {
      return failure("verification_failed", "Ad ID write not confirmed");
    }
    return Object.assign(resultBase(layout), {success: true, updatedFields: ["ad_account_id"], row: publicRow(after, number, layout)});
  } finally {lock.releaseLock();}
}

function updatePageResult(sheet, data) {
  const value = data.page_creation_result, serial = data.expected_serial, previous = data.expected_page_result;
  if (typeof data.email !== "string" || !data.email.trim() ||
      !["", "无法创建主页"].includes(value) || !["", "无法创建主页"].includes(previous) ||
      typeof serial !== "string" || serial !== "" && !/^[1-9][0-9]*$/.test(serial)) return failure("invalid_fields", "Invalid Page result");
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return failure("busy", "Busy, retry later");
  try {
    const layout = resolveLayout(sheet);
    if (!layout || !layout.columns.page_creation_result) return failure("sheet_schema", "Page header missing");
    const last = sheet.getLastRow();
    const values = last < 2 ? [] : sheet.getRange(2, layout.columns.email, last - 1, 1).getDisplayValues();
    const matches = [];
    values.forEach((row, index) => {if (normalizeEmail(row[0]) === normalizeEmail(data.email)) matches.push(index + 2);});
    if (matches.length !== 1) return failure("duplicate_or_missing_email", "Unique email required");
    const number = matches[0], before = sheet.getRange(number, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(before, layout, "email")) !== normalizeEmail(data.email) ||
        cell(before, layout, "adsPowerId").trim() !== serial) return failure("binding_changed", "Account binding changed");
    const existing = cell(before, layout, "page_creation_result");
    if (existing !== previous && existing !== value) return failure("page_result_conflict", "Page result changed");
    if (!sameLayout(sheet, layout)) return failure("schema_changed", "Headers changed");
    if (existing !== value) {
      sheet.getRange(number, layout.columns.page_creation_result, 1, 1).setValues([[value]]);
      SpreadsheetApp.flush();
    }
    if (!sameLayout(sheet, layout)) return failure("verification_failed", "Headers changed");
    const after = sheet.getRange(number, 1, 1, layout.width).getDisplayValues()[0];
    if (normalizeEmail(cell(after, layout, "email")) !== normalizeEmail(data.email) ||
        cell(after, layout, "adsPowerId").trim() !== serial || cell(after, layout, "page_creation_result") !== value)
      return failure("verification_failed", "Page result not confirmed");
    return Object.assign(resultBase(layout), {success: true, updatedFields: ["page_creation_result"], row: publicRow(after, number, layout)});
  } finally {lock.releaseLock();}
}

function doPost(e) {
  try {
    if (!e || !e.postData || !e.postData.contents) return jsonResponse(failure("invalid_request", "Empty request"));
    let data;
    try { data = JSON.parse(e.postData.contents); }
    catch (error) { return jsonResponse(failure("invalid_request", "Invalid JSON")); }
    if (!data || typeof data !== "object" || Array.isArray(data)) return jsonResponse(failure("invalid_request", "Invalid request"));
    const key = PropertiesService.getScriptProperties().getProperty("API_KEY");
    if (!key || data.token !== key) return jsonResponse(failure("unauthorized", "Unauthorized"));
    const action = data.action || "read";
    if (!["read", "read_pending", "update", "update_ad_id", "update_page"].includes(action)) return jsonResponse(failure("unsupported_action", "Unsupported action"));
    const sheet = SpreadsheetApp.openById(SPREADSHEET_ID).getSheetByName(SHEET_NAME);
    if (!sheet) return jsonResponse(failure("sheet_not_found", "Sheet not found"));
    if (action === "update") return jsonResponse(updateRow(sheet, data));
    if (action === "update_ad_id") return jsonResponse(updateAdAccountId(sheet, data));
    if (action === "update_page") return jsonResponse(updatePageResult(sheet, data));
    const layout = resolveLayout(sheet);
    if (!layout) return jsonResponse(failure("sheet_schema", "Required headers missing or duplicated"));
    return jsonResponse(listRows(sheet, data, action === "read_pending", layout));
  } catch (error) {
    console.error(error && error.stack ? error.stack : String(error));
    return jsonResponse(failure("internal", "Internal error"));
  }
}

function jsonResponse(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}
