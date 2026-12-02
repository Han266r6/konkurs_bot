import crypto from 'node:crypto';
import fs from 'node:fs';
import http from 'node:http';
import path from 'node:path';

const BOT_TOKEN = (process.env.BOT_TOKEN || '').trim();
const ADMIN_IDS = (process.env.ADMIN_IDS || '')
  .split(',')
  .map((s) => s.trim())
  .filter((s) => /^-?\d+$/.test(s));
const PORT = Number(process.env.PORT) || 3000;
const DATA_PATH = process.env.DATA_PATH || path.resolve(process.cwd(), 'data', 'giveaways.json');

if (!BOT_TOKEN) {
  console.error('Missing BOT_TOKEN environment variable.');
  process.exit(1);
}

// --- JSON Storage ---
function loadData() {
  try {
    if (fs.existsSync(DATA_PATH)) {
      const parsed = JSON.parse(fs.readFileSync(DATA_PATH, 'utf-8'));
      return {
        giveaways: Array.isArray(parsed.giveaways) ? parsed.giveaways : [],
        sessions: parsed.sessions || {},
      };
    }
  } catch (err) {
    console.error('Failed to load JSON data:', err);
  }
  return { giveaways: [], sessions: {} };
}

let db = loadData();
let writeQueue = Promise.resolve();

function saveData() {
  const snapshot = JSON.stringify(db, null, 2);
  writeQueue = writeQueue.then(async () => {
    await fs.promises.mkdir(path.dirname(DATA_PATH), { recursive: true });
    const tmp = DATA_PATH + '.tmp';
    await fs.promises.writeFile(tmp, snapshot, 'utf-8');
    await fs.promises.rename(tmp, DATA_PATH);
  });
  return writeQueue;
}

// --- Telegram API Helper ---
async function tg(method, body) {
  const res = await fetch(`https://api.telegram.org/bot${BOT_TOKEN}/${method}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const json = await res.json();
  if (!json.ok) {
    throw new Error(json.description || `Telegram API error: ${method}`);
  }
  return json.result;
}

function escapeHtml(text = '') {
  return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
}

function isAdmin(userId) {
  return ADMIN_IDS.includes(String(userId));
}

function parseChannelInput(line, fallbackTitle) {
  const trimmed = line.trim();
  if (!trimmed) return null;
  const parts = trimmed.split('|').map((p) => p.trim()).filter(Boolean);
  let chatId = parts[0];
  let inviteUrl = parts[1] || '';
  let title = parts[2] || '';

  if (chatId.startsWith('https://t.me/') || chatId.startsWith('http://t.me/')) {
    const slug = chatId.replace(/^https?:\/\/t\.me\//, '').split('/')[0];
    if (slug && !slug.startsWith('+')) {
      inviteUrl = inviteUrl || chatId;
      chatId = '@' + slug;
    }
  }
  if (!chatId.startsWith('@') && !/^-?\d+$/.test(chatId)) {
    chatId = '@' + chatId.replace(/^@+/, '');
  }
  if (!inviteUrl) {
    inviteUrl = chatId.startsWith('@') ? `https://t.me/${chatId.slice(1)}` : 'https://t.me/';
  }
  if (!title) {
    title = chatId.startsWith('@') ? chatId : fallbackTitle;
  }
  return { chatId, inviteUrl, title };
}

// --- Keyboards ---
const ADMIN_KEYBOARD = {
  keyboard: [
    [{ text: '🎁 Создать розыгрыш' }, { text: '🎲 Выбрать победителей' }],
    [{ text: '📋 Мои розыгрыши' }, { text: '📢 Каналы подписки' }],
    [{ text: '❓ Помощь' }, { text: '🔄 Обновить меню' }],
  ],
  resize_keyboard: true,
  is_persistent: true,
};

const CANCEL_KEYBOARD = {
  keyboard: [[{ text: '❌ Отмена' }]],
  resize_keyboard: true,
  one_time_keyboard: true,
};

const USER_KEYBOARD = {
  keyboard: [
    [{ text: '🎉 Активные конкурсы' }, { text: '✅ Моё участие' }],
    [{ text: '❓ Правила' }],
  ],
  resize_keyboard: true,
  is_persistent: true,
};

function buildChannelMarkup(gw) {
  const rows = [];
  for (const sp of gw.sponsorChannels) {
    if (sp.inviteUrl && sp.inviteUrl.startsWith('http')) {
      rows.push([{ text: `📢 Подписаться: ${sp.title}`, url: sp.inviteUrl }]);
    }
  }
  const btnText = gw.status === 'active'
    ? `🎁 Участвовать (${gw.participants.length})`
    : `🔒 Завершён (${gw.participants.length})`;
  rows.push([{ text: btnText, callback_data: `join:${gw.id}` }]);
  return { inline_keyboard: rows };
}

// --- Subscription Check across Main + Sponsor Channels ---
async function checkAllSubscriptions(userId, channels) {
  const missing = [];
  for (const ch of channels) {
    try {
      const m = await tg('getChatMember', { chat_id: ch.chatId, user_id: userId });
      const ok =
        m.status === 'creator' ||
        m.status === 'administrator' ||
        m.status === 'member' ||
        (m.status === 'restricted' && m.is_member === true);
      if (!ok) missing.push(ch);
    } catch {
      missing.push(ch);
    }
  }
  return missing;
}

// --- Unbiased Fisher-Yates Draw ---
function pickRandomWinners(participants, requestedCount) {
  const pool = [...participants];
  const count = Math.max(1, Math.min(pool.length, requestedCount));
  for (let i = pool.length - 1; i > 0; i--) {
    const j = crypto.randomInt(0, i + 1);
    [pool[i], pool[j]] = [pool[j], pool[i]];
  }
  return pool.slice(0, count);
}

async function runDrawAndNotifyAdmin(gwId, count, triggerAdminId) {
  const gw = db.giveaways.find((g) => g.id === gwId);
  if (!gw) return;

  if (gw.participants.length === 0) {
    await tg('sendMessage', {
      chat_id: triggerAdminId,
      text: `В конкурсе «${gw.title}» пока 0 участников.`,
      reply_markup: ADMIN_KEYBOARD,
    });
    return;
  }

  const winners = pickRandomWinners(gw.participants, count);
  gw.status = 'completed';
  gw.lastDraw = { drawnAt: new Date().toISOString(), count: winners.length, winners };
  await saveData();

  const lines = winners.map((w, idx) => {
    const mention = w.username
      ? `@${escapeHtml(w.username)}`
      : `<a href="tg://user?id=${w.userId}">${escapeHtml(w.firstName)}</a>`;
    return `${idx + 1}. ${mention} — ${escapeHtml(w.firstName)} (билет #${w.ticketNumber}, ID: <code>${w.userId}</code>)`;
  });

  const text =
    `🎲 <b>Итоги розыгрыша (только для администратора)</b>\n\n` +
    `Конкурс: <b>${escapeHtml(gw.title)}</b>\n` +
    `Всего участников: <b>${gw.participants.length}</b>\n` +
    `Выбрано победителей: <b>${winners.length}</b>\n\n` +
    `🏆 <b>Победители:</b>\n${lines.join('\n')}`;

  const recipients = Array.from(new Set([String(triggerAdminId), ...ADMIN_IDS]));
  for (const adminId of recipients) {
    try {
      await tg('sendMessage', {
        chat_id: adminId,
        text,
        parse_mode: 'HTML',
        reply_markup: ADMIN_KEYBOARD,
      });
    } catch (err) {
      console.error('Failed to DM admin', adminId, err.message);
    }
  }

  if (gw.channelMessageId) {
    try {
      await tg('editMessageReplyMarkup', {
        chat_id: gw.mainChannel.chatId,
        message_id: gw.channelMessageId,
        reply_markup: buildChannelMarkup(gw),
      });
    } catch {}
  }
}

async function handleCallback(query) {
  const data = query.data || '';

  if (data.startsWith('join:')) {
    const gwId = data.slice(5);
    const gw = db.giveaways.find((g) => g.id === gwId);
    if (!gw) {
      return tg('answerCallbackQuery', { callback_query_id: query.id, text: 'Конкурс не найден.', show_alert: true });
    }
    if (gw.status !== 'active') {
      return tg('answerCallbackQuery', { callback_query_id: query.id, text: 'Розыгрыш уже завершён.', show_alert: true });
    }

    const required = [gw.mainChannel, ...gw.sponsorChannels];
    const missing = await checkAllSubscriptions(query.from.id, required);
    if (missing.length > 0) {
      const names = missing.map((c) => c.title || c.chatId).join(', ');
      return tg('answerCallbackQuery', {
        callback_query_id: query.id,
        text: `❌ Для участия подпишитесь на: ${names}`,
        show_alert: true,
      });
    }

    const existing = gw.participants.find((p) => p.userId === String(query.from.id));
    if (existing) {
      return tg('answerCallbackQuery', {
        callback_query_id: query.id,
        text: `Вы уже участвуете! Ваш билет: #${existing.ticketNumber}`,
        show_alert: true,
      });
    }

    const ticketNumber = gw.participants.length + 1;
    gw.participants.push({
      userId: String(query.from.id),
      username: query.from.username || '',
      firstName: query.from.first_name || 'Участник',
      ticketNumber,
      joinedAt: new Date().toISOString(),
    });
    await saveData();

    await tg('answerCallbackQuery', {
      callback_query_id: query.id,
      text: `✅ Вы участвуете! Ваш номер: #${ticketNumber}`,
      show_alert: true,
    });

    if (gw.channelMessageId) {
      try {
        await tg('editMessageReplyMarkup', {
          chat_id: gw.mainChannel.chatId,
          message_id: gw.channelMessageId,
          reply_markup: buildChannelMarkup(gw),
        });
      } catch {}
    }
    return;
  }

  if (!isAdmin(query.from.id)) {
    return tg('answerCallbackQuery', { callback_query_id: query.id, text: 'Только для администратора.', show_alert: true });
  }

  if (data.startsWith('pick_gw:')) {
    const gwId = data.slice(8);
    const gw = db.giveaways.find((g) => g.id === gwId);
    await tg('answerCallbackQuery', { callback_query_id: query.id });
    if (!gw) return;

    await tg('sendMessage', {
      chat_id: query.from.id,
      text: `🎯 Конкурс: <b>${escapeHtml(gw.title)}</b>\nУчастников: <b>${gw.participants.length}</b>\n\nСколько победителей выбрать?`,
      parse_mode: 'HTML',
      reply_markup: {
        inline_keyboard: [
          [
            { text: '🏆 2 победителя', callback_data: `run_draw:${gw.id}:2` },
            { text: '🏆 4 победителя', callback_data: `run_draw:${gw.id}:4` },
          ],
          [
            { text: '🏆 5 победителей', callback_data: `run_draw:${gw.id}:5` },
            { text: '✏️ Своё число', callback_data: `custom_draw:${gw.id}` },
          ],
        ],
      },
    });
    return;
  }

  if (data.startsWith('custom_draw:')) {
    const gwId = data.slice(12);
    db.sessions[String(query.from.id)] = { step: 'await_custom_draw', targetGwId: gwId };
    await saveData();
    await tg('answerCallbackQuery', { callback_query_id: query.id });
    await tg('sendMessage', {
      chat_id: query.from.id,
      text: 'Введите число победителей (например, 3 или 10):',
      reply_markup: CANCEL_KEYBOARD,
    });
    return;
  }

  if (data.startsWith('run_draw:')) {
    const [, gwId, countStr] = data.split(':');
    await tg('answerCallbackQuery', { callback_query_id: query.id });
    await runDrawAndNotifyAdmin(gwId, parseInt(countStr, 10) || 2, query.from.id);
  }
}

async function handleMessage(msg) {
  if (msg.chat.type !== 'private') return;
  const userId = String(msg.from?.id || msg.chat.id);
  const text = (msg.text || '').trim();

  if (text === '/start' || text === '🔄 Обновить меню') {
    db.sessions[userId] = { step: 'idle' };
    await saveData();
    if (isAdmin(userId)) {
      return tg('sendMessage', {
        chat_id: msg.chat.id,
        text: '👋 <b>Бот-рандомайзер готов.</b>\nИспользуйте готовые кнопки меню внизу экрана.',
        parse_mode: 'HTML',
        reply_markup: ADMIN_KEYBOARD,
      });
    }
    return tg('sendMessage', {
      chat_id: msg.chat.id,
      text: `👋 Привет! Нажимайте кнопку под постом в канале для участия.\nВаш ID: <code>${userId}</code>`,
      parse_mode: 'HTML',
      reply_markup: USER_KEYBOARD,
    });
  }

  if (!isAdmin(userId)) {
    if (text === '🎉 Активные конкурсы') {
      const active = db.giveaways.filter((g) => g.status === 'active');
      const body = active.length
        ? active.map((g, i) => `${i + 1}. <b>${escapeHtml(g.title)}</b> (${g.participants.length} уч.)`).join('\n')
        : 'Активных конкурсов пока нет.';
      return tg('sendMessage', { chat_id: msg.chat.id, text: body, parse_mode: 'HTML', reply_markup: USER_KEYBOARD });
    }
    if (text === '✅ Моё участие') {
      const mine = db.giveaways.filter((g) => g.participants.some((p) => p.userId === userId));
      const body = mine.length
        ? mine.map((g) => `• ${escapeHtml(g.title)} — билет #${g.participants.find((p) => p.userId === userId).ticketNumber}`).join('\n')
        : 'Вы ещё не участвуете.';
      return tg('sendMessage', { chat_id: msg.chat.id, text: body, parse_mode: 'HTML', reply_markup: USER_KEYBOARD });
    }
    return tg('sendMessage', {
      chat_id: msg.chat.id,
      text: 'Подпишитесь на каналы в посте и нажмите кнопку «Участвовать».',
      reply_markup: USER_KEYBOARD,
    });
  }

  if (text === '❌ Отмена') {
    db.sessions[userId] = { step: 'idle' };
    await saveData();
    return tg('sendMessage', { chat_id: msg.chat.id, text: 'Отменено.', reply_markup: ADMIN_KEYBOARD });
  }

  if (text === '🎁 Создать розыгрыш' || text === '/new') {
    db.sessions[userId] = { step: 'await_title' };
    await saveData();
    return tg('sendMessage', { chat_id: msg.chat.id, text: '1/5. Введите название конкурса:', reply_markup: CANCEL_KEYBOARD });
  }

  if (text === '🎲 Выбрать победителей' || text === '/draw') {
    const active = db.giveaways.filter((g) => g.status === 'active');
    if (!active.length) {
      return tg('sendMessage', { chat_id: msg.chat.id, text: 'Нет активных конкурсов.', reply_markup: ADMIN_KEYBOARD });
    }
    return tg('sendMessage', {
      chat_id: msg.chat.id,
      text: 'Выберите конкурс для подведения итогов:',
      reply_markup: {
        inline_keyboard: active.map((g) => [{ text: `${g.title} (${g.participants.length} уч.)`, callback_data: `pick_gw:${g.id}` }]),
      },
    });
  }

  if (text === '📋 Мои розыгрыши' || text === '/list') {
    const body = db.giveaways.length
      ? db.giveaways.slice(0, 10).map((g, i) => `${i + 1}. <b>${escapeHtml(g.title)}</b> — ${g.status === 'active' ? '🟢' : '✅'} ${g.participants.length} уч.`).join('\n')
      : 'Конкурсов пока нет.';
    return tg('sendMessage', { chat_id: msg.chat.id, text: body, parse_mode: 'HTML', reply_markup: ADMIN_KEYBOARD });
  }

  if (text === '📢 Каналы подписки') {
    const active = db.giveaways.filter((g) => g.status === 'active');
    const body = active.length
      ? active.map((g) => `• <b>${escapeHtml(g.title)}</b>: ${[g.mainChannel, ...g.sponsorChannels].map((c) => c.chatId).join(', ')}`).join('\n')
      : 'Нет активных конкурсов.';
    return tg('sendMessage', { chat_id: msg.chat.id, text: body, parse_mode: 'HTML', reply_markup: ADMIN_KEYBOARD });
  }

  if (text === '❓ Помощь' || text === '/help') {
    return tg('sendMessage', {
      chat_id: msg.chat.id,
      text: '1. Добавьте бота админом в ваш канал и каналы-спонсоры.\n2. Нажмите «🎁 Создать розыгрыш».\n3. В нужный день нажмите «🎲 Выбрать победителей» — итоги придут вам в личку.',
      reply_markup: ADMIN_KEYBOARD,
    });
  }

  const s = db.sessions[userId] || { step: 'idle' };

  if (s.step === 'await_title') {
    db.sessions[userId] = { step: 'await_post', title: text };
    await saveData();
    return tg('sendMessage', { chat_id: msg.chat.id, text: '2/5. Введите текст поста для канала:', reply_markup: CANCEL_KEYBOARD });
  }

  if (s.step === 'await_post') {
    db.sessions[userId] = { ...s, step: 'await_main', postText: text };
    await saveData();
    return tg('sendMessage', { chat_id: msg.chat.id, text: '3/5. Введите основной канал (@channel или -100...):', reply_markup: CANCEL_KEYBOARD });
  }

  if (s.step === 'await_main') {
    const mainChannel = parseChannelInput(text, 'Основной канал');
    if (!mainChannel) return tg('sendMessage', { chat_id: msg.chat.id, text: 'Укажите корректный @channel или ID.' });
    db.sessions[userId] = { ...s, step: 'await_sponsors', mainChannel };
    await saveData();
    return tg('sendMessage', {
      chat_id: msg.chat.id,
      text: '4/5. Введите доп. каналы-спонсоры (каждый с новой строки: <code>@sponsor | https://t.me/sponsor</code>) или напишите <b>Нет</b>:',
      parse_mode: 'HTML',
      reply_markup: CANCEL_KEYBOARD,
    });
  }

  if (s.step === 'await_sponsors') {
    const sponsorChannels = [];
    if (!['нет', 'пропустить', '-', 'skip'].includes(text.toLowerCase())) {
      text.split(/\n|,/).forEach((line, i) => {
        const ch = parseChannelInput(line, `Спонсор ${i + 1}`);
        if (ch) sponsorChannels.push(ch);
      });
    }
    db.sessions[userId] = { ...s, step: 'await_count', sponsorChannels };
    await saveData();
    return tg('sendMessage', { chat_id: msg.chat.id, text: '5/5. Число победителей по умолчанию (2, 4, 5):', reply_markup: CANCEL_KEYBOARD });
  }

  if (s.step === 'await_count') {
    const gw = {
      id: 'gw_' + crypto.randomBytes(4).toString('hex'),
      title: s.title,
      postText: s.postText,
      mainChannel: s.mainChannel,
      sponsorChannels: s.sponsorChannels || [],
      defaultWinnersCount: parseInt(text, 10) || 2,
      status: 'active',
      createdAt: new Date().toISOString(),
      participants: [],
    };
    db.giveaways.unshift(gw);
    db.sessions[userId] = { step: 'idle' };
    await saveData();

    try {
      const sent = await tg('sendMessage', {
        chat_id: gw.mainChannel.chatId,
        text: `<b>${escapeHtml(gw.title)}</b>\n\n${escapeHtml(gw.postText)}`,
        parse_mode: 'HTML',
        reply_markup: buildChannelMarkup(gw),
      });
      gw.channelMessageId = sent.message_id;
      await saveData();
      return tg('sendMessage', { chat_id: msg.chat.id, text: `✅ Пост опубликован в ${gw.mainChannel.chatId}!`, reply_markup: ADMIN_KEYBOARD });
    } catch (err) {
      return tg('sendMessage', { chat_id: msg.chat.id, text: `⚠️ Ошибка публикации: ${err.message}`, reply_markup: ADMIN_KEYBOARD });
    }
  }

  if (s.step === 'await_custom_draw' && s.targetGwId) {
    const count = parseInt(text, 10);
    if (!count || count < 1) return tg('sendMessage', { chat_id: msg.chat.id, text: 'Введите число больше 0.' });
    const gwId = s.targetGwId;
    db.sessions[userId] = { step: 'idle' };
    await saveData();
    return runDrawAndNotifyAdmin(gwId, count, msg.chat.id);
  }
}

// --- Render Web Health Server + Telegram Long Polling ---
http
  .createServer((req, res) => {
    res.writeHead(200, { 'Content-Type': 'application/json' });
    res.end(JSON.stringify({ ok: true, giveaways: db.giveaways.length }));
  })
  .listen(PORT, '0.0.0.0', () => {
    console.log(`Render health server listening on port ${PORT}`);
  });

let offset = 0;
async function startBot() {
  const me = await tg('getMe');
  await tg('setMyCommands', {
    commands: [
      { command: 'start', description: 'Открыть меню с кнопками' },
      { command: 'new', description: 'Создать розыгрыш' },
      { command: 'draw', description: 'Выбрать победителей' },
      { command: 'list', description: 'Мои розыгрыши' },
      { command: 'help', description: 'Помощь' },
    ],
  });
  console.log(`Bot started: @${me.username}`);

  while (true) {
    try {
      const updates = await tg('getUpdates', { offset, timeout: 25, allowed_updates: ['message', 'callback_query'] });
      for (const u of updates) {
        offset = u.update_id + 1;
        if (u.callback_query) await handleCallback(u.callback_query);
        else if (u.message) await handleMessage(u.message);
      }
    } catch (err) {
      console.error('Polling error:', err.message);
      await new Promise((r) => setTimeout(r, 3000));
    }
  }
}

startBot();
