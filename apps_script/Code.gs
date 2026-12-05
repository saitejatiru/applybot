// ApplyBot Gmail watcher. Reads mail only (gmail.readonly). Never writes to Gmail.
// Script properties needed: NOTION_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
const TRACKER_DB = '42d9d87d-dcea-81b9-af4a-c307b0e6bd9a';

function props_() { return PropertiesService.getScriptProperties(); }

function setup() {
  ['NOTION_TOKEN', 'TELEGRAM_BOT_TOKEN', 'TELEGRAM_CHAT_ID'].forEach(function (k) {
    if (!props_().getProperty(k)) throw new Error('Add this script property first: ' + k);
  });
  ScriptApp.getProjectTriggers().forEach(function (t) { ScriptApp.deleteTrigger(t); });
  ScriptApp.newTrigger('watch').timeBased().everyMinutes(10).create();
  push_('ApplyBot watcher is on. Checking every 10 minutes.');
  watch();
}

function notion_(method, path, body) {
  const options = {
    method: method, contentType: 'application/json', muteHttpExceptions: true,
    headers: { Authorization: 'Bearer ' + props_().getProperty('NOTION_TOKEN'), 'Notion-Version': '2022-06-28' }
  };
  if (body) options.payload = JSON.stringify(body);
  const res = UrlFetchApp.fetch('https://api.notion.com/v1/' + path, options);
  if (res.getResponseCode() !== 200) throw new Error('Notion ' + res.getResponseCode() + ' on ' + path);
  return JSON.parse(res.getContentText());
}

function push_(text) {
  const res = UrlFetchApp.fetch('https://api.telegram.org/bot' + props_().getProperty('TELEGRAM_BOT_TOKEN') + '/sendMessage', {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    payload: JSON.stringify({ chat_id: props_().getProperty('TELEGRAM_CHAT_ID'), text: text.slice(0, 3500) })
  });
  if (res.getResponseCode() !== 200) throw new Error('Telegram ' + res.getResponseCode());
}

function header_(msg, name) {
  const h = (msg.payload.headers || []).filter(function (x) { return x.name.toLowerCase() === name; })[0];
  return h ? h.value : '';
}

function trackedRows_() {
  let rows = [], cursor = null;
  do {
    const page = notion_('post', 'databases/' + TRACKER_DB + '/query', cursor ? { start_cursor: cursor } : {});
    rows = rows.concat(page.results);
    cursor = page.has_more ? page.next_cursor : null;
  } while (cursor);
  return rows.filter(function (r) { return r.properties.Email.email; });
}

function watch() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(1000)) return;
  try {
    const failures = [];
    trackedRows_().forEach(function (row) {
      try { checkRow_(row); } catch (e) { failures.push(String(e)); }
    });
    if (failures.length) throw new Error(failures.length + ' contact(s) failed: ' + failures[0]);
  } catch (e) {
    // Needs attention: tell the owner, at most once every 6 hours.
    const last = Number(props_().getProperty('LAST_ERROR_PUSH') || 0);
    if (Date.now() - last > 6 * 3600 * 1000) {
      props_().setProperty('LAST_ERROR_PUSH', String(Date.now()));
      push_('ApplyBot needs attention: ' + e);
    }
    throw e;
  } finally {
    lock.releaseLock();
  }
}

function list_(q) { return Gmail.Users.Messages.list('me', { q: q, maxResults: 20 }).messages || []; }

function checkRow_(row) {
  const email = row.properties.Email.email.trim();
  const name = row.properties.Name.title.map(function (t) { return t.plain_text; }).join('') || email;
  const sent = list_('in:sent to:' + email + ' newer_than:45d');
  const incoming = {};
  list_('from:' + email + ' newer_than:45d').forEach(function (m) { incoming[m.id] = true; });
  const threads = {};
  sent.forEach(function (m) { threads[m.threadId] = true; });

  let sentAt = null;
  Object.keys(threads).forEach(function (id) {
    Gmail.Users.Threads.get('me', id, { format: 'metadata' }).messages.forEach(function (m) {
      const labels = m.labelIds || [];
      if (labels.indexOf('DRAFT') !== -1) return;
      if (labels.indexOf('SENT') !== -1) {
        const at = Number(m.internalDate);
        if (!sentAt || at < sentAt) sentAt = at;
      } else {
        incoming[m.id] = true;
      }
    });
  });

  const update = {};
  if (sentAt && !row.properties['Sent at'].date) {
    update['Sent at'] = { date: { start: new Date(sentAt).toISOString() } };
    update['Status'] = { select: { name: 'Sent' } };
  }

  Object.keys(incoming).forEach(function (id) {
    if (props_().getProperty('seen_' + id)) return;
    const msg = Gmail.Users.Messages.get('me', id, { format: 'metadata', metadataHeaders: ['From', 'Subject'] });
    // Only mail that arrived after the first send counts as a reply.
    if (sentAt && Number(msg.internalDate) < sentAt) return;
    if (!sentAt && !row.properties['Sent at'].date) return;
    const from = header_(msg, 'from');
    const bounce = /mailer-daemon|postmaster/i.test(from);
    push_((bounce ? 'BOUNCE' : 'REPLY') + ' · ' + name + '\nFrom: ' + from + '\nSubject: ' + header_(msg, 'subject') + '\n\n' + (msg.snippet || ''));
    update['Status'] = { select: { name: bounce ? 'Bounced' : 'Replied' } };
    update['Reply at'] = { date: { start: new Date(Number(msg.internalDate)).toISOString() } };
    props_().setProperty('seen_' + id, '1');
    console.log('reply_seen row=' + row.id);
  });

  if (Object.keys(update).length) {
    notion_('patch', 'pages/' + row.id, { properties: update });
    if (update['Sent at']) console.log('sent_seen row=' + row.id);
  }
}

// T1: a label change must be refused. The message id does not exist, so nothing can change either way.
function testCannotChangeMail() {
  try {
    Gmail.Users.Messages.modify({ addLabelIds: ['STARRED'] }, 'me', '0000000000000000');
  } catch (e) {
    const refused = /insufficient|permission|scope|403/i.test(String(e));
    console.log((refused ? 'T1 PASS: Gmail refused the label change. ' : 'T1 CHECK: unexpected error. ') + e);
    return;
  }
  console.log('T1 FAIL: the label call was accepted.');
}
