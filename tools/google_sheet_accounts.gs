/** Google Sheets API v5. A=email B=password C=name D=SOCKS5 E=status F=AdsPower编号 G=完成日期 H=Page. */
const SPREADSHEET_ID = "YOUR_SPREADSHEET_ID";
const SHEET_NAME = "Sheet1";
const API_VERSION = "v5";

function setupApiKey() {
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty("API_KEY")) return;
  // Existing deployments retain their original key. Do not regenerate it during upgrades.
  props.setProperty("API_KEY", Utilities.getUuid() + Utilities.getUuid());
}

function resultBase() {
  return {apiVersion: API_VERSION, source: SPREADSHEET_ID + "/" + SHEET_NAME};
}

function failure(code, message) {
  return Object.assign(resultBase(), {success: false, error_code: code, error: message});
}

function normalizeEmail(value) {
  return String(value).trim().toLowerCase();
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

function publicRow(row, number) {
  return {rowNumber: number, email: row[0], name: row[2], status: row[4], adsPowerId: row[5],
    completed_on: completionDate(row[6]), page_creation_result: row[7] === "无法创建主页" ? row[7] : ""};
}

function listRows(sheet, data, pending) {
  const last = sheet.getLastRow();
  const values = last < 2 ? [] : sheet.getRange(2, 1, last - 1, Math.min(8, sheet.getMaxColumns())).getDisplayValues();
  const counts = new Map();
  values.forEach(row => {
    const email = normalizeEmail(row[0]);
    if (email) counts.set(email, (counts.get(email) || 0) + 1);
  });
  const records = [];
  for (let index = 0; index < values.length; index++) {
    const row = values[index];
    if (!normalizeEmail(row[0])) continue;
    if (pending && (row[4] !== "NEW" || row[5].trim() !== "")) continue;
    if (pending && counts.get(normalizeEmail(row[0])) !== 1) {
      return failure("duplicate_email", "Candidate email appears more than once; no tasks returned");
    }
    const item = publicRow(row, index + 2);
    if (pending) {
      item.email_password = row[1];
      item.proxy = row[3];
    }
    records.push(item);
  }
  const limit = Math.min(Math.max(parseInt(data.limit, 10) || 20, 1), 100);
  const offset = Math.max(parseInt(data.offset, 10) || 0, 0);
  const rows = records.slice(offset, offset + limit);
  return Object.assign(resultBase(), {success: true, sheet: SHEET_NAME, total: records.length,
    offset: offset, limit: limit, hasMore: offset + rows.length < records.length, rows: rows});
}

function updateRow(sheet, data) {
  if (typeof data.email !== "string" || !data.email.trim()) return failure("invalid_email", "email required");
  const updates = data.updates;
  if (!updates || typeof updates !== "object" || Array.isArray(updates) ||
      Object.keys(updates).some(key => !["adsPowerId", "completed_on", "page_creation_result"].includes(key)) ||
      !Object.prototype.hasOwnProperty.call(updates, "adsPowerId") ||
      !Object.prototype.hasOwnProperty.call(updates, "completed_on")) {
    return failure("invalid_fields", "adsPowerId and completed_on required; status is read-only");
  }
  const number = updates.adsPowerId;
  if (typeof number !== "string" || !/^[0-9]+$/.test(number) || !/[1-9]/.test(number)) {
    return failure("invalid_number", "adsPowerId must be the positive AdsPower serial_number");
  }
  const completed = updates.completed_on;
  const hasPageResult = Object.prototype.hasOwnProperty.call(updates, "page_creation_result");
  if (hasPageResult && updates.page_creation_result !== "无法创建主页") {
    return failure("invalid_page_result", "Unsupported page creation result");
  }
  if (typeof completed !== "string" || completionDate(completed) !== completed) {
    return failure("invalid_date", "completed_on must be the actual completion date YYYY-MM-DD");
  }
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return failure("busy", "Busy, retry later");
  try {
    const last = sheet.getLastRow();
    const emails = last < 2 ? [] : sheet.getRange(2, 1, last - 1, 1).getDisplayValues();
    const matches = [];
    emails.forEach((row, index) => {
      if (normalizeEmail(row[0]) === normalizeEmail(data.email)) matches.push(index + 2);
    });
    if (matches.length === 0) return failure("email_not_found", "Email not found; no changes made");
    if (matches.length !== 1) return failure("duplicate_email", "Multiple rows match; no changes made");
    const rowNumber = matches[0];
    const before = sheet.getRange(rowNumber, 1, 1, 7).getDisplayValues()[0];
    if (normalizeEmail(before[0]) !== normalizeEmail(data.email)) return failure("sheet_changed", "Sheet changed during lookup");
    const existing = before[5].trim();
    const existingDate = String(before[6] || "").trim();
    // Same result retry is idempotent. A different existing number must never be overwritten.
    if (existing && existing !== number) return failure("number_conflict", "Existing number differs; manual check required");
    if (existingDate && completionDate(existingDate) !== completed) {
      return failure("date_conflict", "Existing completion date differs; manual check required");
    }
    let existingPage = "";
    if (hasPageResult) {
      if (sheet.getMaxColumns() >= 8) {
        const header = sheet.getRange(1, 8, 1, 1).getDisplayValues()[0][0].trim();
        existingPage = sheet.getRange(rowNumber, 8, 1, 1).getDisplayValues()[0][0].trim();
        if ((header && header !== "Page" && header !== "主页创建结果") ||
            (existingPage && existingPage !== updates.page_creation_result)) {
          return failure("page_result_conflict", "Column H or page result differs; no changes made");
        }
        if (!header && last >= 2 && sheet.getRange(2, 8, last - 1, 1).getDisplayValues()
              .some(row => row[0].trim() && row[0].trim() !== "无法创建主页")) {
          return failure("page_result_conflict", "Column H contains unrelated data; no changes made");
        }
      } else {
        sheet.insertColumnsAfter(sheet.getMaxColumns(), 8 - sheet.getMaxColumns());
      }
      if (!sheet.getRange(1, 8, 1, 1).getDisplayValues()[0][0].trim()) {
        sheet.getRange(1, 8, 1, 1).setValues([["Page"]]);
      }
    }
    if (!existing || !existingDate || hasPageResult && !existingPage) {
      // Interpret the provided calendar day in the sheet's own timezone, never the retry clock.
      const dateValue = Utilities.parseDate(completed, sheet.getParent().getSpreadsheetTimeZone(), "yyyy-MM-dd");
      sheet.getRange(rowNumber, 7, 1, 1).setNumberFormat('yyyy"年"m"月"d"日"');
      sheet.getRange(rowNumber, 6, 1, hasPageResult ? 3 : 2)
        .setValues([hasPageResult ? [number, dateValue, updates.page_creation_result] : [number, dateValue]]);
      SpreadsheetApp.flush();
    }
    const after = sheet.getRange(rowNumber, 1, 1, Math.min(8, sheet.getMaxColumns())).getDisplayValues()[0];
    if (normalizeEmail(after[0]) !== normalizeEmail(data.email) || after[5].trim() !== number || completionDate(after[6]) !== completed ||
        hasPageResult && after[7] !== updates.page_creation_result) {
      return failure("verification_failed", "Write not confirmed; retry result only");
    }
    return Object.assign(resultBase(), {success: true, sheet: SHEET_NAME,
      updatedFields: hasPageResult ? ["adsPowerId", "completed_on", "page_creation_result"] : ["adsPowerId", "completed_on"],
      row: publicRow(after, rowNumber)});
  } finally {
    lock.releaseLock();
  }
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
    if (!["read", "read_pending", "update"].includes(action)) return jsonResponse(failure("unsupported_action", "Unsupported action"));
    const sheet = SpreadsheetApp.openById(SPREADSHEET_ID).getSheetByName(SHEET_NAME);
    if (!sheet) return jsonResponse(failure("sheet_not_found", "Sheet not found"));
    const result = action === "update" ? updateRow(sheet, data) : listRows(sheet, data, action === "read_pending");
    return jsonResponse(result);
  } catch (error) {
    // Concrete Google exceptions stay in the owner's execution log, never in HTTP responses.
    console.error(error && error.stack ? error.stack : String(error));
    return jsonResponse(failure("internal", "Internal error"));
  }
}

function jsonResponse(data) {
  return ContentService.createTextOutput(JSON.stringify(data)).setMimeType(ContentService.MimeType.JSON);
}
