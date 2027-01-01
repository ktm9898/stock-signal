function getAuthPin() {
  const pin = PropertiesService.getScriptProperties().getProperty("AUTH_PIN");
  return pin ? String(pin).trim() : "";
}

function getGuestPin() {
  const pin = PropertiesService.getScriptProperties().getProperty("GUEST_PIN");
  return pin ? String(pin).trim() : "";
}

function setupSheets() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();

  // 1. Buy Candidates Sheet Header Enforce
  let buySheet = ss.getSheetByName("Buy_Candidates") || ss.insertSheet("Buy_Candidates");
  buySheet.getRange("A1:O1").setValues([["Date", "Ticker", "Name", "Stage", "AI_Prob", "ADX", "Prev_ADX", "Minus_DI", "Prev_Minus_DI", "Plus_DI", "RSI", "BB_Pct", "Disparity20", "VolumeRatio", "ClosePrice"]]);
  buySheet.getRange("A1:O1").setFontWeight("bold").setBackground("#e0f2fe");

  // 2. User Holdings Sheet Header Enforce
  let holdingsSheet = ss.getSheetByName("User_Holdings") || ss.insertSheet("User_Holdings");
  if (holdingsSheet.getLastRow() === 0) {
    holdingsSheet.getRange("A1:E1").setValues([["DateAdded", "Ticker", "Name", "BuyPrice", "Notes"]]);
    holdingsSheet.getRange("A1:E1").setFontWeight("bold").setBackground("#fef3c7");
  }

  // 3. Sell Signals Sheet Header Enforce
  let sellSheet = ss.getSheetByName("Sell_Signals") || ss.insertSheet("Sell_Signals");
  sellSheet.getRange("A1:P1").setValues([["Date", "Ticker", "Name", "BuyPrice", "CurrPrice", "ReturnRate", "ADX", "Prev_ADX", "Minus_DI", "Plus_DI", "RSI", "BB_Pct", "Disparity20", "VolumeRatio", "Status", "Details"]]);
  sellSheet.getRange("A1:P1").setFontWeight("bold").setBackground("#fee2e2");

  // 4. Execution Logs Sheet Header Enforce
  let logSheet = ss.getSheetByName("Execution_Logs") || ss.insertSheet("Execution_Logs");
  logSheet.getRange("A1:E1").setValues([["Timestamp", "Status", "ScannedCount", "CandidatesCount", "Message"]]);
  logSheet.getRange("A1:E1").setFontWeight("bold").setBackground("#dcfce7");

  // 5. KOSPI 200 All Metrics Sheet Header Enforce
  let allSheet = ss.getSheetByName("KOSPI200_All_Metrics") || ss.insertSheet("KOSPI200_All_Metrics");
  allSheet.getRange("A1:AD1").setValues([["Date", "Ticker", "Name", "ADX", "Minus_DI", "Plus_DI", "RSI", "BB_Pct", "MACD", "MACD_Signal", "MACD_Osc", "Stoch_K", "Stoch_D", "Disparity20", "VolumeRatio", "ClosePrice", "Status", "prev_ADX", "prev_Minus_DI", "prev_Plus_DI", "prev_RSI", "prev_BB_Pct", "prev_MACD", "prev_MACD_Signal", "prev_MACD_Osc", "prev_Stoch_K", "prev_Stoch_D", "prev_Disparity20", "prev_VolumeRatio", "prev_ClosePrice"]]);
  allSheet.getRange("A1:AD1").setFontWeight("bold").setBackground("#f3e8ff");

  // 6. User Holdings Status Sheet Header Enforce
  let hStatusSheet = ss.getSheetByName("User_Holdings_Status") || ss.insertSheet("User_Holdings_Status");
  hStatusSheet.getRange("A1:P1").setValues([["Date", "Ticker", "Name", "BuyPrice", "CurrPrice", "ReturnRate", "ADX", "Prev_ADX", "Minus_DI", "Plus_DI", "RSI", "BB_Pct", "Disparity20", "VolumeRatio", "Status", "Details"]]);
  hStatusSheet.getRange("A1:P1").setFontWeight("bold").setBackground("#e0f2fe");

  // 7. KOSDAQ 150 All Metrics Sheet Header Enforce
  let kosdaqSheet = ss.getSheetByName("KOSDAQ150_All_Metrics") || ss.insertSheet("KOSDAQ150_All_Metrics");
  kosdaqSheet.getRange("A1:AD1").setValues([["Date", "Ticker", "Name", "ADX", "Minus_DI", "Plus_DI", "RSI", "BB_Pct", "MACD", "MACD_Signal", "MACD_Osc", "Stoch_K", "Stoch_D", "Disparity20", "VolumeRatio", "ClosePrice", "Status", "prev_ADX", "prev_Minus_DI", "prev_Plus_DI", "prev_RSI", "prev_BB_Pct", "prev_MACD", "prev_MACD_Signal", "prev_MACD_Osc", "prev_Stoch_K", "prev_Stoch_D", "prev_Disparity20", "prev_VolumeRatio", "prev_ClosePrice"]]);
  kosdaqSheet.getRange("A1:AD1").setFontWeight("bold").setBackground("#e0e7ff");

  // 8. Strategy Slots Sheet Header Enforce
  let slotsSheet = ss.getSheetByName("Strategy_Slots") || ss.insertSheet("Strategy_Slots");
  slotsSheet.getRange("A1:U1").setValues([["SlotID", "Name", "Memo", "Market", "Period", "StartDate", "EndDate", "ScaleInDrop", "ScaleInMultiplier", "StopLoss", "TakeProfit", "TradeAmount", "BuyRules", "SellRules", "UpdatedAt", "IsActive", "PriorityIndicator", "PriorityOrder", "MaxBuyCount", "CutoffScore", "ScaleInCutoffScore"]]);
  slotsSheet.getRange("A1:U1").setFontWeight("bold").setBackground("#dbeafe");
}

function doGet(e) {
  const inputPin = e.parameter.pin ? String(e.parameter.pin).trim() : "";
  const authPin = getAuthPin();
  const action = e.parameter.action || "all";
  const ss = SpreadsheetApp.getActiveSpreadsheet();

  const guestPin = getGuestPin();

  // 0. Dedicated PIN Verification Action (Dual-PIN: Admin vs Guest, with brute-force rate limit)
  if (action === "verify_pin") {
    if (!authPin && !guestPin) {
      return ContentService.createTextOutput(JSON.stringify({ 
        success: true, role: "admin", pinRequired: false, valid: true, message: "No PIN configured" 
      })).setMimeType(ContentService.MimeType.JSON);
    }

    const cache = CacheService.getScriptCache();
    const FAIL_KEY = "VERIFY_PIN_FAIL_COUNT";
    const MAX_FAILS = 10;
    const LOCK_SECONDS = 600;
    let failCount = 0;
    try {
      failCount = parseInt(cache.get(FAIL_KEY) || "0", 10) || 0;
    } catch (err) {}

    if (failCount >= MAX_FAILS) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false, role: null, pinRequired: true, valid: false,
        message: "비밀번호 입력 실패 횟수를 초과했습니다. 10분 후 다시 시도해주세요."
      })).setMimeType(ContentService.MimeType.JSON);
    }

    if (authPin && inputPin === authPin) {
      try { cache.remove(FAIL_KEY); } catch (err) {}
      return ContentService.createTextOutput(JSON.stringify({ 
        success: true, role: "admin", pinRequired: true, valid: true, message: "관리자 인증 성공" 
      })).setMimeType(ContentService.MimeType.JSON);
    }
    if (guestPin && inputPin === guestPin) {
      try { cache.remove(FAIL_KEY); } catch (err) {}
      return ContentService.createTextOutput(JSON.stringify({ 
        success: true, role: "guest", pinRequired: true, valid: true, message: "게스트 인증 성공" 
      })).setMimeType(ContentService.MimeType.JSON);
    }

    try { cache.put(FAIL_KEY, String(failCount + 1), LOCK_SECONDS); } catch (err) {}
    return ContentService.createTextOutput(JSON.stringify({ 
      success: false, role: null, pinRequired: true, valid: false, message: "비밀번호가 올바르지 않습니다." 
    })).setMimeType(ContentService.MimeType.JSON);
  }

  // 1. PIN Authorization Check for Protected Endpoints (Write Actions - Fail-Closed)
  const isProtectedGetAction = (action === "set_active_strategy_slot");
  if (isProtectedGetAction && (!authPin || inputPin !== authPin)) {
    return ContentService.createTextOutput(JSON.stringify({ 
      success: false, 
      status: "error", 
      pinRequired: true, 
      message: "Unauthorized: 관리자 권한이 필요합니다." 
    })).setMimeType(ContentService.MimeType.JSON);
  }

  // 1.5 PIN Authorization Check for Read Endpoints (Requires Admin or Guest PIN)
  const hasPinConfigured = Boolean(authPin || guestPin);
  const isAuthorizedUser = !hasPinConfigured || (authPin && inputPin === authPin) || (guestPin && inputPin === guestPin);
  if (!isAuthorizedUser) {
    return ContentService.createTextOutput(JSON.stringify({ 
      success: false, 
      status: "error", 
      pinRequired: true, 
      message: "접근 권한이 없습니다. 비밀번호를 입력해주세요." 
    })).setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "stock_briefing") {
    const rawTicker = String(e.parameter.ticker || "").trim().toUpperCase();
    const ticker = /^\d+$/.test(rawTicker) ? rawTicker.padStart(6, "0") : rawTicker;
    if (!ticker || !/^[0-9A-Z]{6}$/.test(ticker)) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false,
        message: "유효한 6자리 종목코드가 필요합니다."
      })).setMimeType(ContentService.MimeType.JSON);
    }
    const forceRefresh = String(e.parameter.refresh || "") === "1";
    const result = fetchNaverStockBriefing_(ticker, forceRefresh);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "stock_research_detail") {
    const researchId = String(e.parameter.id || "").trim();
    if (!/^\d+$/.test(researchId)) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false,
        message: "유효한 리서치 ID가 필요합니다."
      })).setMimeType(ContentService.MimeType.JSON);
    }
    const result = fetchNaverResearchDetail_(researchId);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "stock_news_detail") {
    const officeId = String(e.parameter.officeId || "").trim();
    const articleId = String(e.parameter.articleId || "").trim();
    if (!/^\d{1,5}$/.test(officeId) || !/^\d{1,15}$/.test(articleId)) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false,
        message: "유효한 뉴스 기사 ID가 필요합니다."
      })).setMimeType(ContentService.MimeType.JSON);
    }
    const result = fetchNaverNewsDetail_(officeId, articleId);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "stock_finance") {
    const rawTicker = String(e.parameter.ticker || "").trim().toUpperCase();
    const ticker = /^\d+$/.test(rawTicker) ? rawTicker.padStart(6, "0") : rawTicker;
    if (!ticker || !/^[0-9A-Z]{6}$/.test(ticker)) {
      return ContentService.createTextOutput(JSON.stringify({
        success: false,
        message: "유효한 6자리 종목코드가 필요합니다."
      })).setMimeType(ContentService.MimeType.JSON);
    }
    const result = fetchNaverAnnualFinance_(ticker);
    return ContentService.createTextOutput(JSON.stringify(result))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "set_active_strategy_slot") {
    const slotId = parseInt(e.parameter.slotId || "1", 10);
    
    const sheet = ss.getSheetByName("Strategy_Slots");
    if (sheet && sheet.getLastRow() > 1) {
      const lastRow = sheet.getLastRow();
      const lastCol = sheet.getLastColumn();
      const headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(h => String(h || "").trim());
      const activeColIdx = headers.indexOf("IsActive");
      const targetActiveCol = activeColIdx >= 0 ? (activeColIdx + 1) : (lastCol >= 16 ? 16 : lastCol);
      const activeFlags = [];
      for (let i = 2; i <= lastRow; i++) {
        const rowId = parseInt(sheet.getRange(i, 1).getValue(), 10);
        activeFlags.push([rowId === slotId ? "적용중 (ACTIVE)" : ""]);
      }
      sheet.getRange(2, targetActiveCol, activeFlags.length, 1).setValues(activeFlags);
    }

    return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success", activeSlotId: slotId }))
      .setMimeType(ContentService.MimeType.JSON);
  }

  if (action === "get_strategy_slots") {
    let slotsSheet = ss.getSheetByName("Strategy_Slots");
    let slots = [];
    if (slotsSheet && slotsSheet.getLastRow() > 1) {
      const numCols = slotsSheet.getLastColumn();
      const rows = slotsSheet.getRange(2, 1, slotsSheet.getLastRow() - 1, numCols).getValues();
      slots = rows.map((r, idx) => {
        const hasPriority = numCols >= 19;
        const hasActiveCol = numCols >= 16;
        
        let buyRulesIdx = 10, sellRulesIdx = 11, updatedAtIdx = 12, isActiveIdx = 13;
        let scaleInDrop = null, scaleInMultiplier = null;
        let stopLoss = r[7] !== '' && r[7] !== null ? Number(r[7]) : null;
        let takeProfit = r[8] !== '' && r[8] !== null ? Number(r[8]) : null;
        let tradeAmount = r[9] ? Number(r[9]) : 1000000;

        if (hasActiveCol) {
          scaleInDrop = r[7] !== '' && r[7] !== null ? Number(r[7]) : null;
          scaleInMultiplier = r[8] !== '' && r[8] !== null ? Number(r[8]) : null;
          stopLoss = r[9] !== '' && r[9] !== null ? Number(r[9]) : null;
          takeProfit = r[10] !== '' && r[10] !== null ? Number(r[10]) : null;
          tradeAmount = r[11] ? Number(r[11]) : 1000000;
          buyRulesIdx = 12;
          sellRulesIdx = 13;
          updatedAtIdx = 14;
          isActiveIdx = 15;
        }

        const buyRulesRaw = r[buyRulesIdx];
        const sellRulesRaw = r[sellRulesIdx];

        return {
          id: r[0] || (idx + 1),
          name: r[1] || `전략 ${idx + 1}`,
          memo: r[2] || '',
          isEmpty: (r[1] && String(r[1]).includes('비어있음')) || !buyRulesRaw,
          market: r[3] || 'ALL',
          period: r[4] || '5Y',
          startDate: r[5] || '',
          endDate: r[6] || '',
          scaleInDrop: scaleInDrop,
          scaleInMultiplier: scaleInMultiplier,
          stopLoss: stopLoss,
          takeProfit: takeProfit,
          tradeAmount: tradeAmount,
          buyRules: buyRulesRaw ? JSON.parse(buyRulesRaw) : [],
          sellRules: sellRulesRaw ? JSON.parse(sellRulesRaw) : [],
          updatedAt: r[updatedAtIdx] || '-',
          isActive: String(r[isActiveIdx] || '').includes('적용') || String(r[isActiveIdx] || '').includes('ACTIVE'),
          priorityIndicator: hasPriority ? (r[16] || '') : '',
          priorityOrder: hasPriority ? (r[17] || '') : '',
          maxBuyCount: hasPriority && r[18] !== '' && r[18] !== null && !isNaN(Number(r[18])) ? Number(r[18]) : null,
          cutoffScore: numCols >= 20 && r[19] !== '' && r[19] !== null && !isNaN(Number(r[19])) ? Number(r[19]) : null,
          scaleInCutoffScore: numCols >= 21 && r[20] !== '' && r[20] !== null && !isNaN(Number(r[20])) ? Number(r[20]) : null
        };
      });
    }
    
    if (slots.length < 10) {
      const jsonStr = PropertiesService.getScriptProperties().getProperty("STRATEGY_SLOTS_JSON");
      if (jsonStr) {
        try { 
          const parsed = JSON.parse(jsonStr);
          if (Array.isArray(parsed) && parsed.length === 10) slots = parsed;
        } catch(err){}
      }
    }
    
    const activeSlotFromSheet = slots.find(s => s.isActive);
    const activeSlotId = activeSlotFromSheet ? activeSlotFromSheet.id : null;
    return ContentService.createTextOutput(JSON.stringify({ success: true, slots: slots, activeSlotId: activeSlotId }))
      .setMimeType(ContentService.MimeType.JSON);
  }

  let result = { success: true, status: "success" };

  if (action === "all" || action === "buy") result.buyCandidates = getSheetData(ss.getSheetByName("Buy_Candidates"));
  if (action === "all" || action === "holdings") result.userHoldings = getSheetData(ss.getSheetByName("User_Holdings"));
  if (action === "all" || action === "holdings_status") result.holdingsStatus = getSheetData(ss.getSheetByName("User_Holdings_Status"));
  if (action === "all" || action === "sell") result.sellSignals = getSheetData(ss.getSheetByName("Sell_Signals"));
  if (action === "all" || action === "logs") result.executionLogs = getSheetData(ss.getSheetByName("Execution_Logs"));
  if (action === "all" || action === "all_metrics" || action === "kospi_metrics") result.allMetrics = getSheetData(ss.getSheetByName("KOSPI200_All_Metrics"));
  if (action === "all" || action === "kosdaq_metrics") result.kosdaqMetrics = getSheetData(ss.getSheetByName("KOSDAQ150_All_Metrics"));

  let activeSlotId = null;
  const slotsSheetForActive = ss.getSheetByName("Strategy_Slots");
  if (slotsSheetForActive && slotsSheetForActive.getLastRow() > 1) {
    const numCols = slotsSheetForActive.getLastColumn();
    const rows = slotsSheetForActive.getRange(2, 1, slotsSheetForActive.getLastRow() - 1, numCols).getValues();
    const hasActiveCol = numCols >= 16;
    const isActiveIdx = hasActiveCol ? 15 : 13;
    for (let i = 0; i < rows.length; i++) {
      const flag = String(rows[i][isActiveIdx] || "");
      if (flag.includes("적용") || flag.includes("ACTIVE")) {
        activeSlotId = rows[i][0] || (i + 1);
        break;
      }
    }
  }
  result.activeSlotId = activeSlotId;

  return ContentService.createTextOutput(JSON.stringify(result)).setMimeType(ContentService.MimeType.JSON);
}

function doPost(e) {
  try {
    const data = JSON.parse(e.postData.contents);
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const authPin = getAuthPin();
    const inputPin = (data.pin || "").toString().trim();

    // 0. PIN Authorization Check for POST (All write actions require Admin AUTH_PIN - Fail-Closed)
    if (!authPin || inputPin !== authPin) {
      return ContentService.createTextOutput(JSON.stringify({ 
        success: false, 
        status: "error", 
        pinRequired: true, 
        message: "Unauthorized: Invalid PIN" 
      })).setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "set_active_strategy_slot") {
      const slotId = parseInt(data.slotId || "1", 10);
      
      setupSheets();
      const sheet = ss.getSheetByName("Strategy_Slots");
      if (sheet && sheet.getLastRow() > 1) {
        const lastRow = sheet.getLastRow();
        const lastCol = sheet.getLastColumn();
        const headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(h => String(h || "").trim());
        const activeColIdx = headers.indexOf("IsActive");
        const targetActiveCol = activeColIdx >= 0 ? (activeColIdx + 1) : (lastCol >= 16 ? 16 : lastCol);
        const activeFlags = [];
        for (let i = 2; i <= lastRow; i++) {
          const rowId = parseInt(sheet.getRange(i, 1).getValue(), 10);
          activeFlags.push([rowId === slotId ? "적용중 (ACTIVE)" : ""]);
        }
        sheet.getRange(2, targetActiveCol, activeFlags.length, 1).setValues(activeFlags);
      }

      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success", activeSlotId: slotId }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "save_strategy_slots") {
      setupSheets();
      const sheet = ss.getSheetByName("Strategy_Slots");
      let activeSlotId = data.activeSlotId ? parseInt(data.activeSlotId, 10) : null;
      if (!activeSlotId && sheet && sheet.getLastRow() > 1) {
        const numCols = sheet.getLastColumn();
        const existingRows = sheet.getRange(2, 1, sheet.getLastRow() - 1, numCols).getValues();
        const hasActiveCol = numCols >= 16;
        const isActiveIdx = hasActiveCol ? 15 : 13;
        for (let i = 0; i < existingRows.length; i++) {
          const flag = String(existingRows[i][isActiveIdx] || "");
          if (flag.includes("적용") || flag.includes("ACTIVE")) {
            activeSlotId = existingRows[i][0] || (i + 1);
            break;
          }
        }
      }
      if (data.slots && Array.isArray(data.slots) && sheet) {
        if (sheet.getLastRow() > 1) {
          sheet.getRange(2, 1, sheet.getLastRow() - 1, Math.max(21, sheet.getLastColumn())).clearContent();
        }
        sheet.getRange("A1:U1").setValues([["SlotID", "Name", "Memo", "Market", "Period", "StartDate", "EndDate", "ScaleInDrop", "ScaleInMultiplier", "StopLoss", "TakeProfit", "TradeAmount", "BuyRules", "SellRules", "UpdatedAt", "IsActive", "PriorityIndicator", "PriorityOrder", "MaxBuyCount", "CutoffScore", "ScaleInCutoffScore"]]);
        const rows = data.slots.map((s, idx) => {
          const currentId = s.id || (idx + 1);
          return [
            currentId,
            s.name || `전략 ${currentId}`,
            s.memo || '',
            s.market || 'ALL',
            s.period || '5Y',
            s.startDate || '',
            s.endDate || '',
            s.scaleInDrop !== null && s.scaleInDrop !== undefined ? s.scaleInDrop : '',
            s.scaleInMultiplier !== null && s.scaleInMultiplier !== undefined ? s.scaleInMultiplier : '',
            s.stopLoss !== null && s.stopLoss !== undefined ? s.stopLoss : '',
            s.takeProfit !== null && s.takeProfit !== undefined ? s.takeProfit : '',
            s.tradeAmount || 1000000,
            JSON.stringify(s.buyRules || []),
            JSON.stringify(s.sellRules || []),
            s.updatedAt || '-',
            currentId === activeSlotId ? "적용중 (ACTIVE)" : "",
            s.priorityIndicator || "",
            s.priorityOrder || "",
            s.maxBuyCount !== null && s.maxBuyCount !== undefined ? s.maxBuyCount : "",
            s.cutoffScore !== null && s.cutoffScore !== undefined ? s.cutoffScore : "",
            s.scaleInCutoffScore !== null && s.scaleInCutoffScore !== undefined ? s.scaleInCutoffScore : ""
          ];
        });
        sheet.getRange(2, 1, rows.length, 21).setValues(rows);
        PropertiesService.getScriptProperties().setProperty("STRATEGY_SLOTS_JSON", JSON.stringify(data.slots));
      }
      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "update_buy_candidates") {
      setupSheets();
      const buySheet = ss.getSheetByName("Buy_Candidates");
      const today = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd HH:mm");
      const todayYMD = extractYMD(new Date());
      
      if (data.candidates && data.candidates.length > 0 && buySheet) {
        const lastRow = buySheet.getLastRow();
        const lastCol = buySheet.getLastColumn();
        const headers = lastRow >= 1 && lastCol >= 1 ? buySheet.getRange(1, 1, 1, lastCol).getValues()[0] : [];
        const tickerColIdx = headers.indexOf("Ticker") >= 0 ? headers.indexOf("Ticker") : 1;
        const stageColIdx = headers.indexOf("Stage") >= 0 ? headers.indexOf("Stage") : 3;
        const dateColIdx = headers.indexOf("Date") >= 0 ? headers.indexOf("Date") : 0;
        const closeColIdx = headers.indexOf("ClosePrice") >= 0 ? headers.indexOf("ClosePrice") : (lastCol >= 15 ? 14 : 12);
        const vrColIdx = headers.indexOf("VolumeRatio") >= 0 ? headers.indexOf("VolumeRatio") : (headers.indexOf("volume_ratio") >= 0 ? headers.indexOf("volume_ratio") : (lastCol >= 15 ? 13 : 11));
        const existingRows = lastRow > 1 ? buySheet.getRange(2, 1, lastRow - 1, lastCol).getValues() : [];
        
        // Map currently active holdings' DateAdded by ticker
        const holdingsSheet = ss.getSheetByName("User_Holdings");
        const holdingDateAddedMap = new Map();
        if (holdingsSheet && holdingsSheet.getLastRow() > 1) {
          const hRows = holdingsSheet.getRange(2, 1, holdingsSheet.getLastRow() - 1, 2).getValues();
          hRows.forEach(hr => {
            const hDate = extractYMD(hr[0]);
            const hTk = normalizeTicker(hr[1]);
            if (hTk) holdingDateAddedMap.set(hTk, hDate);
          });
        }

        data.candidates.forEach(c => {
          const tickerStr = normalizeTicker(c.ticker);
          const isScaleInCand = String(c.priority || c.stage || '').includes('물타기');
          let exists = false;
          for (let i = existingRows.length - 1; i >= 0; i--) {
            const rowTickerStr = normalizeTicker(existingRows[i][tickerColIdx]);
            if (rowTickerStr === tickerStr) {
              const rowStageStr = String(existingRows[i][stageColIdx] || '');
              const rowYMD = extractYMD(existingRows[i][dateColIdx]);

              // Scale-in buy: only deduplicate if the previous scale-in occurred during the CURRENT holding cycle (on or after DateAdded)
              if (isScaleInCand && rowStageStr.includes('물타기')) {
                const currentHoldingDateAdded = holdingDateAddedMap.get(tickerStr);
                if (!currentHoldingDateAdded || !rowYMD || rowYMD >= currentHoldingDateAdded) {
                  exists = true;
                  break;
                }
              }
              // 1) Same-day duplication check
              if (rowYMD && todayYMD && rowYMD === todayYMD) {
                exists = true;
                break;
              }
              // 2) Cross-day identical candle check (same unupdated candle state: both Close and VolumeRatio identical)
              const cleanRowClose = Number(String(existingRows[i][closeColIdx] !== undefined ? existingRows[i][closeColIdx] : "").replace(/[^0-9.-]/g, ""));
              const cleanCandClose = Number(String(c.close).replace(/[^0-9.-]/g, ""));
              const rowVR = Number(String(existingRows[i][vrColIdx] !== undefined ? existingRows[i][vrColIdx] : "").replace(/[^0-9.-]/g, ""));
              const rawCandVR = c.volume_ratio !== undefined ? c.volume_ratio : (c.VolumeRatio !== undefined ? c.VolumeRatio : NaN);
              const candVR = Number(rawCandVR);

              const isSameClose = (!isNaN(cleanRowClose) && !isNaN(cleanCandClose) && cleanRowClose > 0 && cleanRowClose === cleanCandClose);
              const isSameVR = (!isNaN(rowVR) && !isNaN(candVR) && Math.abs(rowVR - candVR) < 0.1);

              if (isSameClose && isSameVR) {
                exists = true;
                break;
              }
            }
          }

          // Keep the FIRST signal timestamp & metrics (do not duplicate)
          if (!exists) {
            buySheet.appendRow([
              today,
              c.ticker,
              c.name,
              c.priority,
              (c.ai_prob !== undefined && c.ai_prob !== null ? c.ai_prob : '-'),
              c.adx,
              c.prev_adx,
              c.minus_di,
              c.prev_minus_di,
              c.plus_di,
              c.rsi,
              (c.b_band_pct !== undefined ? c.b_band_pct : (c.BB_Pct !== undefined ? c.BB_Pct : '-')),
              (c.disparity20 !== undefined && c.disparity20 !== null ? c.disparity20 : (c.Disparity20 !== undefined ? c.Disparity20 : '-')),
              (c.volume_ratio !== undefined ? c.volume_ratio : (c.VolumeRatio !== undefined ? c.VolumeRatio : '-')),
              c.close
            ]);
          }
        });
      }

      // Record Execution Log
      let logSheet = ss.getSheetByName("Execution_Logs");
      if (data.log) {
        logSheet.appendRow([today, data.log.status || "SUCCESS", data.log.scanned || 0, data.candidates ? data.candidates.length : 0, data.log.message || "정상 완료"]);
      } else {
        logSheet.appendRow([today, "SUCCESS", 350, data.candidates ? data.candidates.length : 0, "정상 완료"]);
      }

      // Record KOSPI 200 Metrics (Always Overwrite with Fresh Data)
      const kospiData = data.kospi_stocks || data.all_stocks;
      if (kospiData && kospiData.length > 0) {
        let allSheet = ss.getSheetByName("KOSPI200_All_Metrics");
        if (allSheet) {
          if (allSheet.getLastRow() > 1) {
            allSheet.getRange(2, 1, allSheet.getLastRow() - 1, allSheet.getLastColumn()).clearContent();
          }

          const rows = kospiData.map(s => [
            today, s.ticker, s.name, s.adx, s.minus_di, s.plus_di, s.rsi, 
            (s.b_band_pct !== undefined && s.b_band_pct !== null ? s.b_band_pct : '-'),
            (s.macd !== undefined && s.macd !== null ? s.macd : '-'),
            (s.macd_signal !== undefined && s.macd_signal !== null ? s.macd_signal : '-'),
            (s.macd_osc !== undefined && s.macd_osc !== null ? s.macd_osc : '-'),
            (s.stoch_k !== undefined && s.stoch_k !== null ? s.stoch_k : '-'),
            (s.stoch_d !== undefined && s.stoch_d !== null ? s.stoch_d : '-'),
            (s.disparity20 !== undefined && s.disparity20 !== null ? s.disparity20 : '-'),
            (s.volume_ratio !== undefined && s.volume_ratio !== null ? s.volume_ratio : '-'),
            s.close, s.status,
            (s.prev_adx !== undefined && s.prev_adx !== null ? s.prev_adx : '-'),
            (s.prev_minus_di !== undefined && s.prev_minus_di !== null ? s.prev_minus_di : '-'),
            (s.prev_plus_di !== undefined && s.prev_plus_di !== null ? s.prev_plus_di : '-'),
            (s.prev_rsi !== undefined && s.prev_rsi !== null ? s.prev_rsi : '-'),
            (s.prev_b_band_pct !== undefined && s.prev_b_band_pct !== null ? s.prev_b_band_pct : '-'),
            (s.prev_macd !== undefined && s.prev_macd !== null ? s.prev_macd : '-'),
            (s.prev_macd_signal !== undefined && s.prev_macd_signal !== null ? s.prev_macd_signal : '-'),
            (s.prev_macd_osc !== undefined && s.prev_macd_osc !== null ? s.prev_macd_osc : '-'),
            (s.prev_stoch_k !== undefined && s.prev_stoch_k !== null ? s.prev_stoch_k : '-'),
            (s.prev_stoch_d !== undefined && s.prev_stoch_d !== null ? s.prev_stoch_d : '-'),
            (s.prev_disparity20 !== undefined && s.prev_disparity20 !== null ? s.prev_disparity20 : '-'),
            (s.prev_volume_ratio !== undefined && s.prev_volume_ratio !== null ? s.prev_volume_ratio : '-'),
            (s.prev_close !== undefined && s.prev_close !== null ? s.prev_close : '-')
          ]);
          
          allSheet.getRange(2, 1, rows.length, 30).setValues(rows);
        }
      }

      // Record KOSDAQ 150 Metrics (Always Overwrite with Fresh Data)
      if (data.kosdaq_stocks && data.kosdaq_stocks.length > 0) {
        let kosdaqSheet = ss.getSheetByName("KOSDAQ150_All_Metrics");
        if (kosdaqSheet) {
          if (kosdaqSheet.getLastRow() > 1) {
            kosdaqSheet.getRange(2, 1, kosdaqSheet.getLastRow() - 1, kosdaqSheet.getLastColumn()).clearContent();
          }

          const rows = data.kosdaq_stocks.map(s => [
            today, s.ticker, s.name, s.adx, s.minus_di, s.plus_di, s.rsi, 
            (s.b_band_pct !== undefined && s.b_band_pct !== null ? s.b_band_pct : '-'),
            (s.macd !== undefined && s.macd !== null ? s.macd : '-'),
            (s.macd_signal !== undefined && s.macd_signal !== null ? s.macd_signal : '-'),
            (s.macd_osc !== undefined && s.macd_osc !== null ? s.macd_osc : '-'),
            (s.stoch_k !== undefined && s.stoch_k !== null ? s.stoch_k : '-'),
            (s.stoch_d !== undefined && s.stoch_d !== null ? s.stoch_d : '-'),
            (s.disparity20 !== undefined && s.disparity20 !== null ? s.disparity20 : '-'),
            (s.volume_ratio !== undefined && s.volume_ratio !== null ? s.volume_ratio : '-'),
            s.close, s.status,
            (s.prev_adx !== undefined && s.prev_adx !== null ? s.prev_adx : '-'),
            (s.prev_minus_di !== undefined && s.prev_minus_di !== null ? s.prev_minus_di : '-'),
            (s.prev_plus_di !== undefined && s.prev_plus_di !== null ? s.prev_plus_di : '-'),
            (s.prev_rsi !== undefined && s.prev_rsi !== null ? s.prev_rsi : '-'),
            (s.prev_b_band_pct !== undefined && s.prev_b_band_pct !== null ? s.prev_b_band_pct : '-'),
            (s.prev_macd !== undefined && s.prev_macd !== null ? s.prev_macd : '-'),
            (s.prev_macd_signal !== undefined && s.prev_macd_signal !== null ? s.prev_macd_signal : '-'),
            (s.prev_macd_osc !== undefined && s.prev_macd_osc !== null ? s.prev_macd_osc : '-'),
            (s.prev_stoch_k !== undefined && s.prev_stoch_k !== null ? s.prev_stoch_k : '-'),
            (s.prev_stoch_d !== undefined && s.prev_stoch_d !== null ? s.prev_stoch_d : '-'),
            (s.prev_disparity20 !== undefined && s.prev_disparity20 !== null ? s.prev_disparity20 : '-'),
            (s.prev_volume_ratio !== undefined && s.prev_volume_ratio !== null ? s.prev_volume_ratio : '-'),
            (s.prev_close !== undefined && s.prev_close !== null ? s.prev_close : '-')
          ]);
          
          kosdaqSheet.getRange(2, 1, rows.length, 30).setValues(rows);
        }
      }

      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success", count: data.candidates ? data.candidates.length : 0 }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "update_sell_signals") {
      setupSheets();
      const sheet = ss.getSheetByName("Sell_Signals");
      const today = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd HH:mm");
      const todayYMD = extractYMD(new Date());

      if (data.signals && data.signals.length > 0 && sheet) {
        const lastRow = sheet.getLastRow();
        const lastCol = sheet.getLastColumn();
        const headers = lastRow >= 1 && lastCol >= 1 ? sheet.getRange(1, 1, 1, lastCol).getValues()[0] : [];
        const tickerColIdx = headers.indexOf("Ticker") >= 0 ? headers.indexOf("Ticker") : 1;
        const dateColIdx = headers.indexOf("Date") >= 0 ? headers.indexOf("Date") : 0;
        const priceColIdx = headers.indexOf("CurrPrice") >= 0 ? headers.indexOf("CurrPrice") : 4;
        const existingData = lastRow > 1 ? sheet.getRange(2, 1, lastRow - 1, lastCol).getValues() : [];
        
        data.signals.forEach(s => {
          const tickerStr = normalizeTicker(s.ticker);
          let exists = false;
          for (let i = existingData.length - 1; i >= 0; i--) {
            const rowTickerStr = normalizeTicker(existingData[i][tickerColIdx]);
            if (rowTickerStr === tickerStr) {
              const rowYMD = extractYMD(existingData[i][dateColIdx]);
              // 1) Same-day duplication check
              if (rowYMD && todayYMD && rowYMD === todayYMD) {
                exists = true;
                break;
              }
              // 2) Cross-day identical price check (주말/휴일/장전 동일 캔들 상태 완벽 보존)
              const cleanRowPrice = Number(String(existingData[i][priceColIdx] !== undefined ? existingData[i][priceColIdx] : "").replace(/[^0-9.-]/g, ""));
              const cleanSPrice = Number(String(s.currPrice !== undefined ? s.currPrice : "").replace(/[^0-9.-]/g, ""));
              
              if (!isNaN(cleanRowPrice) && !isNaN(cleanSPrice) && cleanRowPrice > 0 && cleanRowPrice === cleanSPrice) {
                exists = true;
                break;
              }
            }
          }

          // Keep the FIRST sell alert timestamp (do not overwrite/duplicate)
          if (!exists) {
            const detailsText = Array.isArray(s.details) ? s.details.join(", ") : String(s.details || "");
            sheet.appendRow([
              today, s.ticker, s.name, s.buyPrice, s.currPrice, s.returnRate, 
              s.adx || '-', s.prev_adx || '-', s.minus_di || '-', s.plus_di || '-', s.rsi || '-', 
              (s.b_band_pct !== undefined ? s.b_band_pct : (s.BB_Pct !== undefined ? s.BB_Pct : '-')),
              (s.disparity20 !== undefined && s.disparity20 !== null ? s.disparity20 : (s.Disparity20 !== undefined ? s.Disparity20 : '-')),
              (s.volume_ratio !== undefined ? s.volume_ratio : (s.VolumeRatio !== undefined ? s.VolumeRatio : '-')),
              s.signalLevel, detailsText
            ]);
          }
        });
      }
      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "update_holdings_status") {
      setupSheets();
      const sheet = ss.getSheetByName("User_Holdings_Status");
      const today = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd HH:mm");

      if (data.holdings_status && data.holdings_status.length > 0 && sheet) {
        if (sheet.getLastRow() > 1) {
          sheet.getRange(2, 1, sheet.getLastRow() - 1, sheet.getLastColumn()).clearContent();
        }
        const rows = data.holdings_status.map(s => [
          today, s.ticker, s.name, s.buyPrice, s.currPrice, s.returnRate, 
          s.adx || '-', s.prev_adx || '-', s.minus_di || '-', s.plus_di || '-', s.rsi || '-', 
          (s.b_band_pct !== undefined ? s.b_band_pct : (s.BB_Pct !== undefined ? s.BB_Pct : '-')),
          (s.disparity20 !== undefined && s.disparity20 !== null ? s.disparity20 : (s.Disparity20 !== undefined ? s.Disparity20 : '-')),
          (s.volume_ratio !== undefined ? s.volume_ratio : (s.VolumeRatio !== undefined ? s.VolumeRatio : '-')),
          s.signalLevel, Array.isArray(s.details) ? s.details.join(", ") : String(s.details || "")
        ]);
        sheet.getRange(2, 1, rows.length, 16).setValues(rows);
      }
      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "trigger_screener") {
      if (data.slotId) {
        const slotId = parseInt(data.slotId, 10);
        setupSheets();
        const sheet = ss.getSheetByName("Strategy_Slots");
        if (sheet && sheet.getLastRow() > 1) {
          const numCols = sheet.getLastColumn();
          const headers = sheet.getRange(1, 1, 1, numCols).getValues()[0];
          let isActiveColIdx = headers.indexOf("IsActive") + 1;
          if (isActiveColIdx <= 0) isActiveColIdx = 16;
          const lastRow = sheet.getLastRow();
          const activeFlags = [];
          for (let i = 2; i <= lastRow; i++) {
            const rowId = parseInt(sheet.getRange(i, 1).getValue(), 10);
            activeFlags.push([rowId === slotId ? "적용 (ACTIVE)" : ""]);
          }
          sheet.getRange(2, isActiveColIdx, activeFlags.length, 1).setValues(activeFlags);
        }
      }
      const githubToken = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
      if (!githubToken) {
        return ContentService.createTextOutput(JSON.stringify({ 
          success: false, 
          status: "error", 
          message: "구글 앱스 스크립트에 GITHUB_TOKEN 이 설정되어 있지 않습니다. Script Properties에 GITHUB_TOKEN을 추가해주세요." 
        })).setMimeType(ContentService.MimeType.JSON);
      }

      const url = "https://api.github.com/repos/ktm9898/stock-signal/actions/workflows/screener.yml/dispatches";
      const options = {
        method: "post",
        contentType: "application/json",
        headers: {
          "Accept": "application/vnd.github+json",
          "User-Agent": "GoogleAppsScript",
          "Authorization": "Bearer " + githubToken.trim()
        },
        payload: JSON.stringify({ ref: "main" }),
        muteHttpExceptions: true
      };
      
      try {
        const resp = UrlFetchApp.fetch(url, options);
        const code = resp.getResponseCode();
        if (code === 204 || code === 200) {
          return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success", message: "수동 스크리닝이 깃허브 서버에서 시작되었습니다." }))
            .setMimeType(ContentService.MimeType.JSON);
        } else {
          return ContentService.createTextOutput(JSON.stringify({ 
            success: false, 
            status: "error", 
            message: "깃허브 API 오류 (HTTP " + code + "): " + resp.getContentText() 
          })).setMimeType(ContentService.MimeType.JSON);
        }
      } catch (err) {
        return ContentService.createTextOutput(JSON.stringify({ success: false, status: "error", message: "통신 오류: " + err.toString() }))
          .setMimeType(ContentService.MimeType.JSON);
      }
    }

    if (data.action === "trigger_backtest_update") {
      const githubToken = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
      if (!githubToken) {
        return ContentService.createTextOutput(JSON.stringify({ 
          success: false, 
          status: "error", 
          message: "구글 앱스 스크립트에 GITHUB_TOKEN 이 설정되어 있지 않습니다. Script Properties에 GITHUB_TOKEN을 추가해주세요." 
        })).setMimeType(ContentService.MimeType.JSON);
      }

      const url = "https://api.github.com/repos/ktm9898/stock-signal/actions/workflows/update_backtest.yml/dispatches";
      const options = {
        method: "post",
        contentType: "application/json",
        headers: {
          "Accept": "application/vnd.github+json",
          "User-Agent": "GoogleAppsScript",
          "Authorization": "Bearer " + githubToken.trim()
        },
        payload: JSON.stringify({ ref: "main" }),
        muteHttpExceptions: true
      };
      
      try {
        const resp = UrlFetchApp.fetch(url, options);
        const code = resp.getResponseCode();
        if (code === 204 || code === 200) {
          return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success", message: "5년 백테스트 데이터 갱신이 깃허브 클라우드에서 시작되었습니다." }))
            .setMimeType(ContentService.MimeType.JSON);
        } else {
          return ContentService.createTextOutput(JSON.stringify({ 
            success: false, 
            status: "error", 
            message: "깃허브 API 오류 (HTTP " + code + "): " + resp.getContentText() 
          })).setMimeType(ContentService.MimeType.JSON);
        }
      } catch (err) {
        return ContentService.createTextOutput(JSON.stringify({ success: false, status: "error", message: "통신 오류: " + err.toString() }))
          .setMimeType(ContentService.MimeType.JSON);
      }
    }

    if (data.action === "add_user_holding") {
      setupSheets();
      const sheet = ss.getSheetByName("User_Holdings");
      const today = Utilities.formatDate(new Date(), "GMT+9", "yyyy-MM-dd");
      const tickerStr = normalizeTicker(data.ticker);
      
      let isUpdated = false;
      if (sheet && sheet.getLastRow() > 1) {
        const dataRows = sheet.getRange(2, 1, sheet.getLastRow() - 1, sheet.getLastColumn()).getValues();
        for (let i = 0; i < dataRows.length; i++) {
          const rowTicker = normalizeTicker(dataRows[i][1]);
          const rowName = String(dataRows[i][2] || "").trim();
          if ((tickerStr && rowTicker === tickerStr) || (data.name && rowName === String(data.name).trim())) {
            // Update existing holding's BuyPrice (Column 4)
            sheet.getRange(i + 2, 4).setValue(data.buyPrice);
            if (data.name) sheet.getRange(i + 2, 3).setValue(data.name);
            isUpdated = true;
            break;
          }
        }
      }

      if (!isUpdated) {
        sheet.appendRow([today, tickerStr, data.name, data.buyPrice, data.notes || ""]);
      }

      return ContentService.createTextOutput(JSON.stringify({ 
        success: true, 
        status: "success", 
        isUpdated: isUpdated,
        message: isUpdated ? "보유 종목 매수가(평단가)가 수정되었습니다." : "보유 종목이 등록되었습니다." 
      })).setMimeType(ContentService.MimeType.JSON);
    }

    if (data.action === "delete_user_holding") {
      const sheet = ss.getSheetByName("User_Holdings");
      if (sheet && sheet.getLastRow() > 1) {
        const targetTicker = normalizeTicker(data.ticker);
        const targetStr = String(data.ticker).trim();
        const dataRows = sheet.getRange(2, 1, sheet.getLastRow() - 1, sheet.getLastColumn()).getValues();
        for (let i = dataRows.length - 1; i >= 0; i--) {
          const rowTicker = normalizeTicker(dataRows[i][1]);
          const rowName = String(dataRows[i][2] || "").trim();
          if ((targetTicker && rowTicker === targetTicker) || rowName === targetStr || String(dataRows[i][1]).trim() === targetStr) {
            sheet.deleteRow(i + 2);
          }
        }
      }
      return ContentService.createTextOutput(JSON.stringify({ success: true, status: "success" }))
        .setMimeType(ContentService.MimeType.JSON);
    }

    return ContentService.createTextOutput(JSON.stringify({ success: false, status: "error", message: "Unknown action" }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ success: false, status: "error", message: err.toString() }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function getSheetData(sheet) {
  if (!sheet || sheet.getLastRow() <= 1) return [];
  const rows = sheet.getDataRange().getValues();
  const headers = rows[0];
  const data = [];
  for (let i = 1; i < rows.length; i++) {
    let rowObj = {};
    for (let j = 0; j < headers.length; j++) {
      const key = String(headers[j] || "").trim();
      if (!key) continue;
      let val = rows[i][j];
      if (val instanceof Date) {
        val = Utilities.formatDate(val, "GMT+9", "yyyy-MM-dd HH:mm:ss");
      }
      rowObj[key] = val;
    }
    data.push(rowObj);
  }
  return data;
}

function extractYMD(val) {
  if (!val) return "";
  if (val instanceof Date) {
    return Utilities.formatDate(val, "GMT+9", "yyyyMMdd");
  }
  const str = String(val).trim();
  const d = new Date(str);
  if (!isNaN(d.getTime())) {
    return Utilities.formatDate(d, "GMT+9", "yyyyMMdd");
  }
  const match = str.match(/(\d{4})[^\d]+(\d{1,2})[^\d]+(\d{1,2})/);
  if (match) {
    const yyyy = match[1];
    const mm = match[2].padStart(2, '0');
    const dd = match[3].padStart(2, '0');
    return yyyy + mm + dd;
  }
  const matchShort = str.match(/^(\d{1,2})[^\d]+(\d{1,2})/);
  if (matchShort) {
    const currentYear = Utilities.formatDate(new Date(), "GMT+9", "yyyy");
    const mm = matchShort[1].padStart(2, '0');
    const dd = matchShort[2].padStart(2, '0');
    return currentYear + mm + dd;
  }
  return "";
}

function normalizeTicker(t) {
  if (!t) return "";
  const str = String(t).trim().toUpperCase();
  if (/^[0-9A-Z]{6}$/.test(str) && /[A-Z]/.test(str)) {
    return str;
  }
  const digits = str.replace(/[^0-9]/g, "");
  return digits ? digits.padStart(6, "0") : str;
}

/**
 * Automatically triggered by Google Apps Script UI Triggers (⏰ 트리거)
 * to run KOSPI 200 Screener on GitHub Actions.
 */
function triggerGitHubScreener() {
  const now = new Date();
  const kstTime = new Date(now.getTime() + (9 * 60 + now.getTimezoneOffset()) * 60000);
  const yyyy = kstTime.getFullYear();
  const mm = String(kstTime.getMonth() + 1).padStart(2, '0');
  const dd = String(kstTime.getDate()).padStart(2, '0');
  const curDate = `${yyyy}-${mm}-${dd}`;
  const curHour = kstTime.getHours();

  // 2026-11-19 수능일: 정규장이 16:30에 종료되므로 16시 트리거는 건너뛰고 17시에 GitHub Actions 스케줄로 실행
  if (curDate === "2026-11-19" && curHour < 17) {
    Logger.log("Today is CSAT Exam Day (2026-11-19). Market closes at 16:30 KST. Skipping pre-close trigger.");
    return;
  }

  const githubToken = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
  const url = "https://api.github.com/repos/ktm9898/stock-signal/actions/workflows/screener.yml/dispatches";
  const options = {
    method: "post",
    contentType: "application/json",
    headers: {
      "Accept": "application/vnd.github+json",
      "User-Agent": "GoogleAppsScript"
    },
    payload: JSON.stringify({ ref: "main" }),
    muteHttpExceptions: true
  };
  if (githubToken) {
    options.headers["Authorization"] = "Bearer " + githubToken;
  }
  try {
    UrlFetchApp.fetch(url, options);
  } catch (err) {}
}

/**
 * Automatically triggered by Google Apps Script UI Triggers (⏰ 트리거)
 * to run Update 5-Year Backtest Dataset on GitHub Actions (Mon-Fri 17:00~18:00 KST).
 */
function triggerGitHubBacktestUpdate() {
  // KST 기준 주말(토=6, 일=7) 제외
  const dow = Number(Utilities.formatDate(new Date(), "Asia/Seoul", "u"));
  if (dow >= 6) {
    Logger.log("주말이므로 백테스트 데이터 갱신을 건너뜁니다.");
    return;
  }

  const githubToken = PropertiesService.getScriptProperties().getProperty("GITHUB_TOKEN");
  if (!githubToken) {
    throw new Error("Script Properties에 GITHUB_TOKEN이 설정되어 있지 않습니다.");
  }

  const url = "https://api.github.com/repos/ktm9898/stock-signal/actions/workflows/update_backtest.yml/dispatches";
  const resp = UrlFetchApp.fetch(url, {
    method: "post",
    contentType: "application/json",
    headers: {
      "Accept": "application/vnd.github+json",
      "User-Agent": "GoogleAppsScript",
      "Authorization": "Bearer " + githubToken.trim()
    },
    payload: JSON.stringify({ ref: "main" }),
    muteHttpExceptions: true
  });

  const code = resp.getResponseCode();
  if (code !== 204 && code !== 200) {
    throw new Error(`update_backtest dispatch 실패 (HTTP ${code}): ${resp.getContentText()}`);
  }
  Logger.log("Stock Signal 5년 백테스트 데이터 갱신 트리거 성공");
}

/**
 * 수동 실행용 헬퍼 함수: 현재 활성 전략을 시트 N열에 기록하고 동기화합니다.
 */
function syncActiveStrategyToSheet(slotId) {
  if (!slotId) return;
  const targetId = parseInt(slotId, 10);
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  setupSheets();
  const sheet = ss.getSheetByName("Strategy_Slots");
  if (sheet && sheet.getLastRow() >= 1) {
    const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0];
    let isActiveColIdx = headers.indexOf("IsActive") + 1;
    if (isActiveColIdx <= 0) {
      isActiveColIdx = 16;
      sheet.getRange(1, isActiveColIdx).setValue("IsActive").setFontWeight("bold").setBackground("#dbeafe");
    }
    const lastRow = sheet.getLastRow();
    if (lastRow > 1) {
      const activeFlags = [];
      for (let i = 2; i <= lastRow; i++) {
        const rowId = parseInt(sheet.getRange(i, 1).getValue(), 10);
        activeFlags.push([rowId === targetId ? "적용중 (ACTIVE)" : ""]);
      }
      sheet.getRange(2, isActiveColIdx, activeFlags.length, 1).setValues(activeFlags);
    }
  }
}

/**
 * 네이버페이 증권 모바일 API에서 종목별 최근 뉴스(1개월/최대 10건)와
 * 리서치(컨센서스 + 최근 3개월 증권사 리포트 최대 5건)를 실시간 조회합니다.
 * ScriptCache에 20분간 캐싱하여 중복 호출을 최소화합니다.
 */
function fetchNaverStockBriefing_(ticker, forceRefresh) {
  const cacheKey = "stock_briefing_v3_" + ticker;
  const cache = CacheService.getScriptCache();

  if (!forceRefresh) {
    try {
      const cached = cache.get(cacheKey);
      if (cached) {
        const parsed = JSON.parse(cached);
        parsed.cached = true;
        return parsed;
      }
    } catch (e) {
      Logger.log("Briefing cache read error: " + e.message);
    }
  }

  const headers = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://m.stock.naver.com/"
  };

  const newsUrl = "https://m.stock.naver.com/api/news/stock/" + ticker + "?pageSize=15&page=1";
  const integrationUrl = "https://m.stock.naver.com/api/stock/" + ticker + "/integration";

  const now = new Date();
  const newsCutoffMs = now.getTime() - (30 * 24 * 60 * 60 * 1000);
  const researchCutoffMs = now.getTime() - (90 * 24 * 60 * 60 * 1000);

  let newsList = [];
  let researchList = [];
  let consensus = null;
  let stockName = "";
  let warnings = [];

  try {
    const responses = UrlFetchApp.fetchAll([
      { url: newsUrl, headers: headers, muteHttpExceptions: true },
      { url: integrationUrl, headers: headers, muteHttpExceptions: true }
    ]);

    // 1. Parse News (clusters -> representative item per cluster)
    const newsRes = responses[0];
    if (newsRes.getResponseCode() === 200) {
      const rawNews = JSON.parse(newsRes.getContentText() || "[]");
      const allNews = [];
      if (Array.isArray(rawNews)) {
        rawNews.forEach(function (cluster) {
          const items = (cluster && Array.isArray(cluster.items)) ? cluster.items : [];
          if (items.length === 0) return;
          const top = items[0];
          const dtStr = String(top.datetime || "");
          let dtMs = 0;
          let formattedDate = "";
          if (dtStr.length >= 8) {
            const y = parseInt(dtStr.slice(0, 4), 10);
            const m = parseInt(dtStr.slice(4, 6), 10) - 1;
            const d = parseInt(dtStr.slice(6, 8), 10);
            const hh = dtStr.length >= 10 ? parseInt(dtStr.slice(8, 10), 10) : 0;
            const mm = dtStr.length >= 12 ? parseInt(dtStr.slice(10, 12), 10) : 0;
            dtMs = new Date(y, m, d, hh, mm).getTime();
            formattedDate = dtStr.slice(0, 4) + "." + dtStr.slice(4, 6) + "." + dtStr.slice(6, 8)
              + (dtStr.length >= 12 ? (" " + dtStr.slice(8, 10) + ":" + dtStr.slice(10, 12)) : "");
          }
          const cleanBody = decodeHtmlEntities_(String(top.body || "")).replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();
          const cleanTitle = decodeHtmlEntities_(String(top.titleFull || top.title || "")).replace(/<[^>]+>/g, "").replace(/\s+/g, " ").trim();
          const url = top.mobileNewsUrl || (top.officeId && top.articleId ? ("https://n.news.naver.com/mnews/article/" + top.officeId + "/" + top.articleId) : "");
          allNews.push({
            officeId: String(top.officeId || "").trim(),
            articleId: String(top.articleId || "").trim(),
            title: cleanTitle,
            body: cleanBody,
            officeName: decodeHtmlEntities_(String(top.officeName || "")).trim(),
            date: formattedDate,
            ts: dtMs,
            url: url,
            relatedCount: Number(cluster.total || items.length || 1)
          });
        });
      }
      const recentNews = allNews.filter(function (n) { return !n.ts || n.ts >= newsCutoffMs; });
      newsList = (recentNews.length > 0 ? recentNews : allNews).slice(0, 10).map(function (n) {
        return {
          officeId: n.officeId,
          articleId: n.articleId,
          title: n.title,
          body: n.body,
          officeName: n.officeName,
          date: n.date,
          url: n.url,
          relatedCount: n.relatedCount
        };
      });
    } else {
      warnings.push("뉴스 조회 실패 (HTTP " + newsRes.getResponseCode() + ")");
    }

    // 2. Parse Integration (Consensus + Researches)
    const intRes = responses[1];
    if (intRes.getResponseCode() === 200) {
      const intData = JSON.parse(intRes.getContentText() || "{}");
      stockName = String(intData.stockName || "").trim();

      if (intData.consensusInfo && typeof intData.consensusInfo === "object") {
        consensus = {
          priceTargetMean: intData.consensusInfo.priceTargetMean || "",
          recommMean: intData.consensusInfo.recommMean || "",
          createDate: intData.consensusInfo.createDate || ""
        };
      }

      const rawResearches = Array.isArray(intData.researches) ? intData.researches : [];
      const allResearches = rawResearches.map(function (r) {
        const wdt = String(r.wdt || "");
        let dtMs = 0;
        let formattedDate = wdt;
        if (wdt.length === 8) {
          const y = parseInt(wdt.slice(0, 4), 10);
          const m = parseInt(wdt.slice(4, 6), 10) - 1;
          const d = parseInt(wdt.slice(6, 8), 10);
          dtMs = new Date(y, m, d).getTime();
          formattedDate = wdt.slice(0, 4) + "." + wdt.slice(4, 6) + "." + wdt.slice(6, 8);
        }
        return {
          id: r.id ? String(r.id) : "",
          title: decodeHtmlEntities_(String(r.tit || "")).replace(/<[^>]+>/g, "").trim(),
          broker: decodeHtmlEntities_(String(r.bnm || "")).trim(),
          date: formattedDate,
          ts: dtMs,
          url: r.id ? ("https://m.stock.naver.com/investment/research/company/" + r.id) : ""
        };
      });
      const recentResearches = allResearches.filter(function (r) { return !r.ts || r.ts >= researchCutoffMs; });
      researchList = (recentResearches.length > 0 ? recentResearches : allResearches).slice(0, 5).map(function (r) {
        return {
          id: r.id,
          title: r.title,
          broker: r.broker,
          date: r.date,
          url: r.url,
          summary: "",
          attachUrl: ""
        };
      });

      // Parallel-fetch short summary & PDF link for top 5 researches so they show inline right away
      const researchReqs = researchList
        .filter(function (r) { return Boolean(r.id); })
        .map(function (r) {
          return {
            url: "https://m.stock.naver.com/api/research/company/" + r.id,
            headers: headers,
            muteHttpExceptions: true
          };
        });
      if (researchReqs.length > 0) {
        try {
          const detailResponses = UrlFetchApp.fetchAll(researchReqs);
          let respIdx = 0;
          researchList.forEach(function (r) {
            if (!r.id) return;
            const dRes = detailResponses[respIdx++];
            if (dRes && dRes.getResponseCode() === 200) {
              try {
                const dJson = JSON.parse(dRes.getContentText() || "{}");
                const rc = dJson.researchContent || {};
                r.attachUrl = String(rc.attachUrl || "").trim();
                const plain = decodeHtmlEntities_(
                  String(rc.content || "")
                    .replace(/<script[\s\S]*?<\/script>/gi, "")
                    .replace(/<style[\s\S]*?<\/style>/gi, "")
                    .replace(/<br\s*\/?>/gi, " ")
                    .replace(/<\/(p|div|li|h[1-6])>/gi, " ")
                    .replace(/<[^>]+>/g, "")
                ).replace(/\s+/g, " ").trim();
                r.summary = plain.length > 260 ? (plain.slice(0, 260) + "...") : plain;
              } catch (e) {}
            }
          });
        } catch (e) {
          Logger.log("Research summary batch fetch skipped: " + e.message);
        }
      }
    } else {
      warnings.push("리서치 조회 실패 (HTTP " + intRes.getResponseCode() + ")");
    }
  } catch (err) {
    return {
      success: false,
      ticker: ticker,
      message: "네이버 증권 조회 중 오류: " + err.message,
      naverUrl: "https://stock.naver.com/domestic/stock/" + ticker + "/total"
    };
  }

  const payload = {
    success: true,
    ticker: ticker,
    stockName: stockName,
    fetchedAt: Utilities.formatDate(now, "Asia/Seoul", "yyyy-MM-dd HH:mm"),
    cached: false,
    consensus: consensus,
    news: newsList,
    researches: researchList,
    warnings: warnings,
    naverUrl: "https://stock.naver.com/domestic/stock/" + ticker + "/total"
  };

  try {
    const serialized = JSON.stringify(payload);
    if (serialized.length < 90000) {
      cache.put(cacheKey, serialized, 1200); // 20분 캐시
    }
  } catch (e) {
    Logger.log("Briefing cache write skipped: " + e.message);
  }

  return payload;
}

function decodeHtmlEntities_(str) {
  return String(str || "")
    .replace(/&nbsp;/gi, " ")
    .replace(/&quot;/gi, "\"")
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&amp;/gi, "&")
    .replace(/&#(\d+);/g, function (_, dec) { return String.fromCharCode(parseInt(dec, 10)); });
}

/**
 * 네이버페이 증권 리서치 상세 본문 + PDF 첨부 링크 조회 (1시간 캐시)
 */
function fetchNaverResearchDetail_(researchId) {
  const cacheKey = "stock_research_detail_v1_" + researchId;
  const cache = CacheService.getScriptCache();
  try {
    const cached = cache.get(cacheKey);
    if (cached) return JSON.parse(cached);
  } catch (e) {}

  const url = "https://m.stock.naver.com/api/research/company/" + researchId;
  const headers = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://m.stock.naver.com/"
  };

  try {
    const res = UrlFetchApp.fetch(url, { headers: headers, muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) {
      return { success: false, message: "리서치 본문을 불러오지 못했습니다 (HTTP " + res.getResponseCode() + ")." };
    }
    const json = JSON.parse(res.getContentText() || "{}");
    const rc = json.researchContent || {};
    const rawHtml = String(rc.content || "");
    const safeHtml = rawHtml
      .replace(/<script[\s\S]*?<\/script>/gi, "")
      .replace(/<style[\s\S]*?<\/style>/gi, "")
      .replace(/<iframe[\s\S]*?<\/iframe>/gi, "")
      .replace(/\son\w+\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)/gi, "");

    const payload = {
      success: true,
      id: researchId,
      title: String(rc.title || "").trim(),
      brokerName: String(rc.brokerName || "").trim(),
      writeDate: String(rc.writeDate || "").trim(),
      attachUrl: String(rc.attachUrl || "").trim(),
      contentHtml: safeHtml,
      naverUrl: "https://m.stock.naver.com/investment/research/company/" + researchId
    };

    try {
      const serialized = JSON.stringify(payload);
      if (serialized.length < 90000) cache.put(cacheKey, serialized, 3600);
    } catch (e) {}
    return payload;
  } catch (err) {
    return { success: false, message: "리서치 본문 조회 오류: " + err.message };
  }
}

/**
 * 네이버 뉴스 기사 본문(#dic_area) 추출 조회 (1시간 캐시)
 */
function fetchNaverNewsDetail_(officeId, articleId) {
  const cacheKey = "stock_news_detail_v1_" + officeId + "_" + articleId;
  const cache = CacheService.getScriptCache();
  try {
    const cached = cache.get(cacheKey);
    if (cached) return JSON.parse(cached);
  } catch (e) {}

  const articleUrl = "https://n.news.naver.com/mnews/article/" + officeId + "/" + articleId;
  const headers = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://m.stock.naver.com/"
  };

  try {
    const res = UrlFetchApp.fetch(articleUrl, { headers: headers, muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) {
      return { success: false, url: articleUrl, message: "기사 원문을 불러오지 못했습니다 (HTTP " + res.getResponseCode() + ")." };
    }
    const html = res.getContentText() || "";
    let bodyHtml = "";
    const dicMatch = html.match(/<article[^>]*id=["']dic_area["'][^>]*>([\s\S]*?)<\/article>/i);
    if (dicMatch && dicMatch[1]) {
      bodyHtml = dicMatch[1];
    } else {
      const divMatch = html.match(/<div[^>]*id=["']newsct_article["'][^>]*>([\s\S]*?)<\/div>/i);
      if (divMatch && divMatch[1]) bodyHtml = divMatch[1];
    }

    if (!bodyHtml) {
      return { success: false, url: articleUrl, message: "기사 본문 영역을 찾을 수 없습니다. 원문 링크로 확인해 주세요." };
    }

    const cleaned = bodyHtml
      .replace(/<script[\s\S]*?<\/script>/gi, "")
      .replace(/<style[\s\S]*?<\/style>/gi, "")
      .replace(/<span[^>]*class=["'][^"']*end_photo_org[^"']*["'][^>]*>[\s\S]*?<\/span>/gi, "\n")
      .replace(/<em[^>]*class=["'][^"']*img_desc[^"']*["'][^>]*>[\s\S]*?<\/em>/gi, "")
      .replace(/<br\s*\/?>/gi, "\n")
      .replace(/<\/(p|div|li|h[1-6])>/gi, "\n\n")
      .replace(/<[^>]+>/g, "");

    const decoded = decodeHtmlEntities_(cleaned);
    const paragraphs = decoded
      .split(/\n{2,}/)
      .map(function (p) { return p.replace(/\s+/g, " ").trim(); })
      .filter(function (p) { return p.length > 0; });

    const payload = {
      success: true,
      url: articleUrl,
      paragraphs: paragraphs.slice(0, 60)
    };

    try {
      const serialized = JSON.stringify(payload);
      if (serialized.length < 90000) cache.put(cacheKey, serialized, 3600);
    } catch (e) {}
    return payload;
  } catch (err) {
    return { success: false, url: articleUrl, message: "기사 본문 조회 오류: " + err.message };
  }
}

/**
 * fundamentals_350.json에 없는 종목(지수 제외 종목 등)용 네이버 연간 재무 실시간 폴백 (1시간 캐시)
 */
function fetchNaverAnnualFinance_(ticker) {
  const cacheKey = "stock_finance_v1_" + ticker;
  const cache = CacheService.getScriptCache();
  try {
    const cached = cache.get(cacheKey);
    if (cached) return JSON.parse(cached);
  } catch (e) {}

  const url = "https://m.stock.naver.com/api/stock/" + ticker + "/finance/annual";
  const headers = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
    "Referer": "https://m.stock.naver.com/"
  };

  try {
    const res = UrlFetchApp.fetch(url, { headers: headers, muteHttpExceptions: true });
    if (res.getResponseCode() !== 200) {
      return { success: false, message: "연간 재무정보를 찾을 수 없습니다." };
    }
    const json = JSON.parse(res.getContentText() || "{}");
    const fi = json.financeInfo;
    if (!fi || !Array.isArray(fi.trTitleList) || !Array.isArray(fi.rowList)) {
      return { success: false, message: "연간 재무정보 형식이 없습니다." };
    }

    const periods = [];
    const periodKeys = [];
    fi.trTitleList.forEach(function (t) {
      const key = String(t.key || "").trim();
      if (!key) return;
      periodKeys.push(key);
      periods.push({
        label: String(t.title || "").trim().replace(/\.$/, ""),
        e: String(t.isConsensus || "").toUpperCase() === "Y"
      });
    });

    const rows = [];
    fi.rowList.forEach(function (r) {
      const name = String(r.title || "").trim();
      if (!name) return;
      const cols = r.columns || {};
      const vals = periodKeys.map(function (k) {
        const cell = cols[k];
        const raw = cell && cell.value !== undefined && cell.value !== null ? String(cell.value).trim() : "";
        return (!raw || raw.toLowerCase() === "null" || raw.toLowerCase() === "nan") ? "-" : raw;
      });
      rows.push({ name: name, v: vals });
    });

    const payload = {
      success: true,
      ticker: ticker,
      updatedAt: Utilities.formatDate(new Date(), "Asia/Seoul", "yyyy-MM-dd"),
      item: { periods: periods, rows: rows }
    };

    try {
      const serialized = JSON.stringify(payload);
      if (serialized.length < 90000) cache.put(cacheKey, serialized, 3600);
    } catch (e) {}
    return payload;
  } catch (err) {
    return { success: false, message: "연간 재무 조회 오류: " + err.message };
  }
}
