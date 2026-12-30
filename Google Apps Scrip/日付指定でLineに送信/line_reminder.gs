// LINE予約リマインダー(Google Apps Script)
// シート「予約」に日時と本文を書くと、その時刻に自分のLINEへ届きます。
// トークンとユーザーIDはコードに書かず、スクリプトプロパティに入れます。
//   LINE_TOKEN   : チャネルアクセストークン(長期)
//   LINE_USER_ID : あなたのユーザーID(Uで始まる)

const SHEET_NAME = '予約';

// 最初に1回だけ実行(シートと1分ごとのトリガーを作る)
function setup() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  ss.setSpreadsheetTimeZone('Asia/Tokyo');
  const sheet = ss.getSheetByName(SHEET_NAME) || ss.insertSheet(SHEET_NAME);
  sheet.getRange('A1:C1').setValues([['日時', '本文', '状態']]).setFontWeight('bold');
  sheet.setFrozenRows(1);
  sheet.getRange('A2:A').setNumberFormat('yyyy/mm/dd hh:mm')
    .setDataValidation(SpreadsheetApp.newDataValidation()
      .requireDate().setAllowInvalid(false).build());
  sheet.setColumnWidth(1, 150).setColumnWidth(2, 300).setColumnWidth(3, 220);

  ScriptApp.getProjectTriggers()
    .filter(t => t.getHandlerFunction() === 'sendDue')
    .forEach(t => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('sendDue').timeBased().everyMinutes(1).create();
}

// 動作確認用:今すぐ1通送る
function testSend() {
  push_('テストです。届けば設定OKです。');
}

// 1分ごとに自動実行
function sendDue() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return; // 二重送信を防ぐ
  try {
    const sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(SHEET_NAME);
    if (!sheet || sheet.getLastRow() < 2) return;
    const rows = sheet.getRange(2, 1, sheet.getLastRow() - 1, 3).getValues();
    const now = new Date();
    rows.forEach((row, i) => {
      const [when, text, status] = row;
      if (status !== '' || !(when instanceof Date) || text === '' || when > now) return;
      let result;
      try {
        push_(String(text));
        result = '送信済み ' + Utilities.formatDate(new Date(), 'Asia/Tokyo', 'MM/dd HH:mm');
      } catch (e) {
        result = 'エラー: ' + e.message;
      }
      sheet.getRange(i + 2, 3).setValue(result);
      SpreadsheetApp.flush();
    });
  } finally {
    lock.releaseLock();
  }
}

function push_(text) {
  const props = PropertiesService.getScriptProperties();
  const token = props.getProperty('LINE_TOKEN');
  const userId = props.getProperty('LINE_USER_ID');
  if (!token || !userId) throw new Error('スクリプトプロパティが未設定です');
  const res = UrlFetchApp.fetch('https://api.line.me/v2/bot/message/push', {
    method: 'post',
    contentType: 'application/json',
    headers: { Authorization: 'Bearer ' + token.trim() },
    payload: JSON.stringify({ to: userId.trim(), messages: [{ type: 'text', text: text }] }),
    muteHttpExceptions: true
  });
  if (res.getResponseCode() !== 200) {
    throw new Error(res.getResponseCode() + ' ' + res.getContentText());
  }
}
