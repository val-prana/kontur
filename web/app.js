'use strict';

const $ = (id) => document.getElementById(id);
const labels = { new: 'Новая', in_progress: 'В работе', done: 'Готово' };
const state = { user: null, requests: [], selected: null };
const messageDrafts = new Map();
const FILTER_KEY = 'portal-request-filter';
const FILTER_VALUES = ['', 'new', 'in_progress', 'done'];
let listVersion = 0;
let detailVersion = 0;

const dateText = (value) => new Date(value * 1000).toLocaleString('ru-RU');

function readStoredFilter() {
  try {
    const value = sessionStorage.getItem(FILTER_KEY) || '';
    return FILTER_VALUES.includes(value) ? value : '';
  } catch (error) {
    return '';
  }
}

function storeFilter(value) {
  try {
    if (value) sessionStorage.setItem(FILTER_KEY, value);
    else sessionStorage.removeItem(FILTER_KEY);
  } catch (error) {
    // Фильтр продолжает работать в текущей странице, даже если хранилище недоступно.
  }
}

function clearStoredFilter() {
  try {
    sessionStorage.removeItem(FILTER_KEY);
  } catch (error) {
    // Хранилище недоступно — сбрасывать нечего.
  }
}

function notice(text, isError = false) {
  const box = $('notice');
  box.textContent = text;
  box.dataset.error = String(Boolean(isError));
}

function clearLoginErrors() {
  $('login-error').textContent = '';
  $('password-error').textContent = '';
  $('login-form-error').textContent = '';
  $('login').removeAttribute('aria-invalid');
  $('password').removeAttribute('aria-invalid');
}

function showLoginFieldError(field, message) {
  const input = $(field);
  $(field + '-error').textContent = message;
  input.setAttribute('aria-invalid', 'true');
  input.focus();
}

function showLoginError(error) {
  if (error.field === 'login' || error.field === 'password') {
    showLoginFieldError(error.field, error.message);
  } else {
    $('login-form-error').textContent = error.message;
  }
}

function clearCreateErrors() {
  $('title-error').textContent = '';
  $('body-error').textContent = '';
  $('create-form-error').textContent = '';
  $('title').removeAttribute('aria-invalid');
  $('body').removeAttribute('aria-invalid');
}

function showCreateError(error) {
  if (error.field === 'title' || error.field === 'body') {
    const input = $(error.field);
    $(error.field + '-error').textContent = error.message;
    input.setAttribute('aria-invalid', 'true');
    input.focus();
  } else {
    $('create-form-error').textContent = error.message;
  }
}

function validateRequestFields(title, body) {
  const cleanTitle = title.trim();
  const cleanBody = body.trim();
  const errors = {};
  if (cleanTitle.length < 3 || cleanTitle.length > 80) {
    errors.title = 'Тема должна содержать от 3 до 80 символов.';
  }
  if (cleanBody.length < 10 || cleanBody.length > 2000) {
    errors.body = 'Описание должно содержать от 10 до 2000 символов.';
  }
  return { title: cleanTitle, body: cleanBody, errors };
}

function clearMessageErrors() {
  $('text-error').textContent = '';
  $('message-form-error').textContent = '';
  $('text').removeAttribute('aria-invalid');
}

function showMessageError(error) {
  if (error.field === 'text') {
    $('text-error').textContent = error.message;
    $('text').setAttribute('aria-invalid', 'true');
    $('text').focus();
  } else {
    $('message-form-error').textContent = error.message;
  }
}

function validateMessageText(text) {
  const cleanText = text.trim();
  const error = cleanText.length < 1 || cleanText.length > 1000
    ? 'Сообщение должно содержать от 1 до 1000 символов.'
    : '';
  return { text: cleanText, error };
}

async function api(path, method = 'GET', body) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 10000);
  const options = {
    method,
    credentials: 'same-origin',
    cache: 'no-store',
    signal: controller.signal,
    headers: {}
  };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  try {
    const response = await fetch('/api' + path, options);
    let data = null;
    try { data = await response.json(); } catch (error) { data = null; }
    if (!response.ok) {
      const failure = new Error((data && data.error) || 'Запрос не выполнен. Попробуйте ещё раз.');
      failure.status = response.status;
      failure.field = data && data.field;
      throw failure;
    }
    return data || {};
  } catch (error) {
    if (error.name === 'AbortError') {
      throw new Error('Сервер долго не отвечает. Проверьте, что окно запуска открыто, и повторите действие.');
    }
    if (error instanceof TypeError) {
      throw new Error('Нет связи с сервером. Проверьте, что окно запуска открыто, и повторите действие.');
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

function setListState(text, isError = false) {
  const node = $('list-state');
  node.textContent = text;
  node.classList.toggle('error', isError);
}

function clearDetailView() {
  $('detail').hidden = true;
  $('detail').removeAttribute('aria-busy');
  $('detail-title').textContent = '';
  $('detail-status').textContent = '';
  $('detail-status').removeAttribute('data-status');
  $('detail-body').textContent = '';
  $('detail-meta').textContent = '';
  $('detail-error').textContent = '';
  $('history').replaceChildren();
  $('messages').replaceChildren();
  $('message-form').hidden = true;
  $('closed').hidden = true;
  $('text').value = '';
  clearMessageErrors();
}

function clearRequestView() {
  state.requests = [];
  state.selected = null;
  messageDrafts.clear();
  listVersion++;
  detailVersion++;
  $('request-list').removeAttribute('aria-busy');
  $('request-list').replaceChildren();
  setListState('');
  $('filter').value = '';
  $('refresh').disabled = false;
  $('create-form').reset();
  clearCreateErrors();
  $('create-panel').hidden = true;
  clearDetailView();
  $('message-form').reset();
  $('create-submit').disabled = false;
  $('create-submit').textContent = 'Сохранить заявку';
  $('message-submit').disabled = false;
  $('message-submit').textContent = 'Отправить сообщение';
}

function showChecking() {
  $('checking-view').hidden = false;
  $('auth-view').hidden = true;
  $('dashboard').hidden = true;
  $('logout').hidden = true;
  $('identity').textContent = '';
  $('checking-title').textContent = 'Проверяем сеанс…';
  $('checking-text').textContent = 'Подождите немного.';
  $('checking-error').textContent = '';
  $('retry-check').hidden = true;
  $('retry-check').disabled = false;
  $('retry-check').textContent = 'Повторить';
}

function showCheckError(error) {
  $('checking-view').hidden = false;
  $('auth-view').hidden = true;
  $('dashboard').hidden = true;
  $('logout').hidden = true;
  $('identity').textContent = '';
  $('checking-title').textContent = 'Не удалось проверить вход';
  $('checking-text').textContent = 'Проверьте, что окно с сервером открыто, и повторите проверку.';
  $('checking-error').textContent = error.message;
  $('retry-check').hidden = false;
  $('retry-check').disabled = false;
  $('retry-check').textContent = 'Повторить';
  $('retry-check').focus();
}

function showLogin() {
  state.user = null;
  clearStoredFilter();
  clearRequestView();
  $('checking-view').hidden = true;
  $('auth-view').hidden = false;
  $('dashboard').hidden = true;
  $('logout').hidden = true;
  $('identity').textContent = '';
  $('user-label').textContent = '';
  $('login').value = '';
  $('password').value = '';
  $('logout').disabled = false;
  $('logout').textContent = 'Выйти';
  $('login-submit').disabled = false;
  $('login-submit').textContent = 'Войти';
  clearLoginErrors();
  $('login').focus();
}

function showCabinet(user) {
  state.user = user;
  clearRequestView();
  $('checking-view').hidden = true;
  $('auth-view').hidden = true;
  $('dashboard').hidden = false;
  $('logout').hidden = false;
  $('identity').textContent = user.label;
  $('user-label').textContent = user.label;
  $('dash-title').textContent = user.role === 'operator' ? 'Заявки клиентов' : 'Мои заявки';
  $('filter').value = readStoredFilter();
  $('login').value = '';
  $('password').value = '';
  $('create-panel').hidden = false;
  $('logout').disabled = false;
  $('logout').textContent = 'Выйти';
  $('login-submit').disabled = false;
  $('login-submit').textContent = 'Войти';
  clearLoginErrors();
  $('dash-title').focus();
}

function renderRequests() {
  const list = $('request-list');
  list.replaceChildren();
  const filter = $('filter').value;
  const visible = state.requests.filter((item) => !filter || item.status === filter);
  if (!state.requests.length) {
    setListState('Заявок пока нет. Нажмите «Новая заявка», чтобы создать первую.');
    return;
  }
  if (!visible.length) {
    setListState('Заявок с выбранным статусом нет. Всего заявок: ' + state.requests.length + '. Выберите «Все статусы».');
    return;
  }
  setListState(filter
    ? 'Найдено: ' + visible.length + ' из ' + state.requests.length
    : 'Заявок: ' + state.requests.length);
  for (const item of visible) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'request-item';
    button.setAttribute('aria-current', String(item.id === state.selected));

    const title = document.createElement('strong');
    title.textContent = '#' + item.id + ' · ' + item.title;

    const badge = document.createElement('span');
    badge.className = 'badge';
    badge.dataset.status = item.status;
    badge.textContent = labels[item.status] || item.status;

    const meta = document.createElement('small');
    const owner = state.user && state.user.role === 'operator' ? item.owner_label + ' · ' : '';
    meta.textContent = owner + 'Обновлено: ' + dateText(item.updated_at);

    button.append(title, badge, meta);
    button.addEventListener('click', () => { openRequest(item.id); });
    list.append(button);
  }
}

function renderHistory(history) {
  const list = $('history');
  list.replaceChildren();
  if (!history.length) {
    const item = document.createElement('li');
    item.textContent = 'История пока пуста.';
    list.append(item);
    return;
  }
  for (const entry of history) {
    const item = document.createElement('li');
    item.textContent = (labels[entry.status] || entry.status) +
      ' · ' + entry.actor_label + ' · ' + dateText(entry.created_at);
    list.append(item);
  }
}

function renderMessages(messages) {
  const box = $('messages');
  box.replaceChildren();
  if (!messages.length) {
    const empty = document.createElement('p');
    empty.className = 'hint';
    empty.textContent = 'Сообщений пока нет. Можно задать вопрос по этой заявке.';
    box.append(empty);
    return;
  }
  for (const message of messages) {
    const article = document.createElement('article');
    article.className = 'message';

    const author = document.createElement('strong');
    author.textContent = message.author_label;

    const text = document.createElement('p');
    text.textContent = message.text;

    const time = document.createElement('small');
    time.textContent = dateText(message.created_at);

    article.append(author, text, time);
    box.append(article);
  }
}

async function loadRequests() {
  const version = ++listVersion;
  setListState('Загружаем заявки…');
  $('refresh').disabled = true;
  $('request-list').setAttribute('aria-busy', 'true');
  try {
    const data = await api('/requests');
    if (version !== listVersion || !state.user) return false;
    state.requests = data.requests || [];
    renderRequests();
    return true;
  } catch (error) {
    if (version !== listVersion) return false;
    if (error.status === 401) {
      if (state.user) sessionExpired();
      return false;
    }
    state.requests = [];
    $('request-list').replaceChildren();
    setListState('Не удалось загрузить заявки: ' + error.message, true);
    return false;
  } finally {
    if (version === listVersion) {
      $('refresh').disabled = false;
      $('request-list').removeAttribute('aria-busy');
    }
  }
}

function showDetailLoading(id) {
  $('create-panel').hidden = true;
  $('detail').hidden = false;
  $('detail').setAttribute('aria-busy', 'true');
  $('detail-title').textContent = 'Загружаем заявку #' + id + '…';
  $('detail-status').textContent = '';
  $('detail-status').removeAttribute('data-status');
  $('detail-body').textContent = '';
  $('detail-meta').textContent = '';
  $('detail-error').textContent = '';
  $('history').replaceChildren();
  $('messages').replaceChildren();
  $('message-form').hidden = true;
  $('closed').hidden = true;
  clearMessageErrors();
}

function showDetail(data) {
  const request = data.request;
  $('create-panel').hidden = true;
  $('detail').hidden = false;
  $('detail-title').textContent = '#' + request.id + ' · ' + request.title;
  $('detail-status').textContent = labels[request.status] || request.status;
  $('detail-status').dataset.status = request.status;
  $('detail-body').textContent = request.body;
  $('detail-meta').textContent = 'Заявитель: ' + request.owner_label +
    ' · Создано: ' + dateText(request.created_at) +
    ' · Обновлено: ' + dateText(request.updated_at);
  $('detail-error').textContent = '';
  renderHistory(data.history || []);
  renderMessages(data.messages || []);
  $('detail').removeAttribute('aria-busy');
  $('text').value = messageDrafts.get(request.id) || '';
  const done = request.status === 'done';
  $('message-form').hidden = done;
  $('closed').hidden = !done;
}

function showDetailError(id, message) {
  $('create-panel').hidden = true;
  $('detail').hidden = false;
  $('detail').removeAttribute('aria-busy');
  $('detail-title').textContent = 'Заявка #' + id;
  $('detail-status').textContent = '';
  $('detail-status').removeAttribute('data-status');
  $('detail-body').textContent = '';
  $('detail-meta').textContent = '';
  $('detail-error').textContent = 'Не удалось открыть заявку: ' + message;
  $('history').replaceChildren();
  $('messages').replaceChildren();
  $('message-form').hidden = true;
  $('closed').hidden = true;
  clearMessageErrors();
}

async function openRequest(id) {
  const version = ++detailVersion;
  state.selected = id;
  renderRequests();
  showDetailLoading(id);
  try {
    const data = await api('/requests/' + id);
    if (version !== detailVersion || !state.user) return;
    showDetail(data);
  } catch (error) {
    if (version !== detailVersion) return;
    if (error.status === 401) {
      if (state.user) sessionExpired();
      return;
    }
    showDetailError(id, error.message);
  }
}

function sessionExpired() {
  showLogin();
  notice('Сеанс завершён. Войдите снова.', true);
  $('login').focus();
}

$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = $('login-submit');
  if (button.disabled) return;

  clearLoginErrors();
  notice('');
  const login = $('login').value.trim();
  const password = $('password').value;

  if (!login) {
    showLoginFieldError('login', 'Введите логин.');
    return;
  }
  if (!password) {
    showLoginFieldError('password', 'Введите пароль.');
    return;
  }

  button.disabled = true;
  button.textContent = 'Входим…';
  $('login-form').setAttribute('aria-busy', 'true');
  try {
    const data = await api('/login', 'POST', { login, password });
    showCabinet(data.user);
    notice('Вход выполнен.');
    loadRequests();
  } catch (error) {
    showLoginError(error);
  } finally {
    button.disabled = false;
    button.textContent = 'Войти';
    $('login-form').removeAttribute('aria-busy');
  }
});

$('logout').addEventListener('click', async () => {
  const button = $('logout');
  if (button.disabled) return;

  button.disabled = true;
  button.textContent = 'Выходим…';
  notice('');
  try {
    await api('/logout', 'POST', {});
    showLogin();
    notice('Вы вышли из портала.');
    $('login').focus();
  } catch (error) {
    if (error.status === 401) {
      showLogin();
      notice('');
      $('login').focus();
    } else {
      notice(error.message, true);
    }
  } finally {
    button.disabled = false;
    button.textContent = 'Выйти';
  }
});

$('new-request').addEventListener('click', () => {
  detailVersion++;
  state.selected = null;
  clearDetailView();
  $('create-panel').hidden = false;
  renderRequests();
  $('title').focus();
});

$('refresh').addEventListener('click', async () => {
  if ($('refresh').disabled) return;
  notice('');
  const user = state.user;
  const selected = state.selected;
  const loaded = await loadRequests();
  if (!loaded || state.user !== user || !selected) return;
  if (state.requests.some((item) => item.id === selected)) {
    await openRequest(selected);
  } else {
    state.selected = null;
    clearDetailView();
    $('create-panel').hidden = false;
    renderRequests();
  }
});

$('filter').addEventListener('change', () => {
  storeFilter($('filter').value);
  renderRequests();
});

$('create-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = $('create-submit');
  if (button.disabled) return;

  clearCreateErrors();
  notice('');
  const checked = validateRequestFields($('title').value, $('body').value);

  if (checked.errors.title) {
    $('title-error').textContent = checked.errors.title;
    $('title').setAttribute('aria-invalid', 'true');
  }
  if (checked.errors.body) {
    $('body-error').textContent = checked.errors.body;
    $('body').setAttribute('aria-invalid', 'true');
  }
  if (checked.errors.title || checked.errors.body) {
    (checked.errors.title ? $('title') : $('body')).focus();
    return;
  }

  button.disabled = true;
  button.textContent = 'Сохраняем…';
  $('new-request').disabled = true;
  $('refresh').disabled = true;
  $('create-form').setAttribute('aria-busy', 'true');
  const user = state.user;
  try {
    const data = await api('/requests', 'POST', { title: checked.title, body: checked.body });
    if (state.user !== user) return;
    $('create-form').reset();
    clearCreateErrors();
    notice('Заявка #' + data.id + ' сохранена.');
    const detailPromise = openRequest(data.id);
    const listPromise = loadRequests();
    await Promise.all([detailPromise, listPromise]);
    if (state.user === user && state.selected === data.id) $('detail-title').focus();
  } catch (error) {
    if (state.user !== user) return;
    if (error.status === 401) {
      sessionExpired();
      return;
    }
    showCreateError(error);
  } finally {
    button.disabled = false;
    button.textContent = 'Сохранить заявку';
    $('new-request').disabled = false;
    $('refresh').disabled = false;
    $('create-form').removeAttribute('aria-busy');
  }
});

$('message-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const button = $('message-submit');
  if (button.disabled) return;
  const target = state.selected;
  if (!target) return;

  clearMessageErrors();
  notice('');
  const checked = validateMessageText($('text').value);
  if (checked.error) {
    $('text-error').textContent = checked.error;
    $('text').setAttribute('aria-invalid', 'true');
    $('text').focus();
    return;
  }

  button.disabled = true;
  button.textContent = 'Отправляем…';
  $('message-form').setAttribute('aria-busy', 'true');
  const user = state.user;
  try {
    await api('/requests/' + target + '/messages', 'POST', { text: checked.text });
    if (state.user !== user) return;
    messageDrafts.delete(target);
    $('message-form').reset();
    clearMessageErrors();
    notice('Сообщение отправлено.');
    if (state.selected === target) {
      await Promise.all([openRequest(target), loadRequests()]);
      if (state.user === user && state.selected === target) {
        if ($('message-form').hidden) $('detail-title').focus();
        else $('text').focus();
      }
    } else {
      await loadRequests();
    }
  } catch (error) {
    if (state.user !== user) return;
    if (error.status === 401) {
      sessionExpired();
      return;
    }
    if (error.status === 409) {
      notice(error.message, true);
      if (state.selected === target && state.user) {
        await openRequest(target);
        if (state.selected === target) $('detail-title').focus();
      }
      return;
    }
    showMessageError(error);
  } finally {
    button.disabled = false;
    button.textContent = 'Отправить сообщение';
    $('message-form').removeAttribute('aria-busy');
  }
});

$('title').addEventListener('input', () => {
  $('title-error').textContent = '';
  $('create-form-error').textContent = '';
  $('title').removeAttribute('aria-invalid');
});

$('body').addEventListener('input', () => {
  $('body-error').textContent = '';
  $('create-form-error').textContent = '';
  $('body').removeAttribute('aria-invalid');
});

$('text').addEventListener('input', () => {
  if (state.selected !== null) messageDrafts.set(state.selected, $('text').value);
  $('text-error').textContent = '';
  $('message-form-error').textContent = '';
  $('text').removeAttribute('aria-invalid');
});

$('login').addEventListener('input', () => {
  $('login-error').textContent = '';
  $('login-form-error').textContent = '';
  $('login').removeAttribute('aria-invalid');
});

$('password').addEventListener('input', () => {
  $('password-error').textContent = '';
  $('login-form-error').textContent = '';
  $('password').removeAttribute('aria-invalid');
});

async function start() {
  showChecking();
  try {
    const data = await api('/me');
    showCabinet(data.user);
    loadRequests();
  } catch (error) {
    if (error.status === 401) showLogin();
    else showCheckError(error);
  }
}

$('retry-check').addEventListener('click', () => {
  start();
});

start();
