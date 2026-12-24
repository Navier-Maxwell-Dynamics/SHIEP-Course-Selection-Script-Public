import { classify, normalize } from './eams.mjs';

const $ = id => document.getElementById(id);
const endpoint = '/eams/stdElectCourse!';
const origin = 'https://jw.shiep.edu.cn';
const status = message => $('status').textContent = message;

// Chrome serializes these functions into the selected tab. Only inspect SHIEP frames.
function inspectBatch() {
  if (location.origin !== 'https://jw.shiep.edu.cn' || !location.pathname.startsWith('/eams/')) return;
  const url = new URL(location.href);
  const resources = performance.getEntriesByType('resource').map(entry => new URL(entry.name))
    .filter(item => item.origin === location.origin);
  const data = resources.findLast(item => item.pathname === '/eams/stdElectCourse!data.action');
  const counts = resources.findLast(item => item.pathname === '/eams/stdElectCourse!queryStdCount.action');
  const profile = url.searchParams.get('electionProfile.id') || url.searchParams.get('profileId') ||
    data?.searchParams.get('profileId') || document.querySelector('[name="electionProfile.id"]')?.value;
  if (!/^\d{1,20}$/.test(profile)) return;
  return { profile, project: counts?.searchParams.get('projectId'), semester: counts?.searchParams.get('semesterId') };
}

async function requestInPage(path, body) {
  if (location.origin !== 'https://jw.shiep.edu.cn') return null;
  const response = await fetch(path, {
    method: body ? 'POST' : 'GET', body: body ? new URLSearchParams(body) : undefined,
    headers: { 'X-Requested-With': 'XMLHttpRequest' }, credentials: 'same-origin',
    redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) return null;
  return await response.text();
}

async function currentBatch() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.url?.startsWith(origin + '/')) throw Error('请切换到教务系统的选课页。');
  const frames = await chrome.scripting.executeScript({
    target: { tabId: tab.id, allFrames: true }, world: 'MAIN', func: inspectBatch,
  });
  const batches = frames.filter(frame => typeof frame.result?.profile === 'string' &&
    /^\d{1,20}$/.test(frame.result.profile));
  if (!batches.length) throw Error('请进入具体选课批次，等课程列表加载后重试。');
  if (new Set(batches.map(frame => frame.result.profile)).size > 1) throw Error('检测到多个批次，请仅打开一个选课批次。');
  const frame = batches.find(f => f.result.project && f.result.semester) || batches[0];
  const { profile, project, semester } = frame.result;
  return { profile, project, semester, target: { tabId: tab.id, documentIds: [frame.documentId] } };
}

async function pageRequest(batch, path, body = null) {
  const [frame] = await chrome.scripting.executeScript({ target: batch.target, func: requestInPage, args: [endpoint + path, body] });
  if (!frame?.result) throw Error('教务请求失败，请检查网络与登录状态。');
  return frame.result;
}

async function catalogFor(batch) {
  const { profile, project, semester } = batch;
  const text = await pageRequest(batch, 'data.action?profileId=' + profile);
  if (/过快|频繁/.test(text) && !text.includes('lessonJSONs')) throw Error('教务系统提示操作频繁，请稍后同步。');
  const array = text.match(/lessonJSONs\s*=\s*(\[[\s\S]*\])\s*;?/)?.[1];
  if (!array) throw Error('未找到课程数据，请检查登录状态和批次开放时间。');
  const lessons = JSON5.parse(array);
  let counts = {};
  if (/^\d+$/.test(project) && /^\d+$/.test(semester)) {
    try {
      const body = await pageRequest(batch, 'queryStdCount.action?' + new URLSearchParams({ projectId: project, semesterId: semester }));
      const object = body.slice(body.indexOf('{'), body.lastIndexOf('}') + 1);
      counts = JSON5.parse(object.replace(/([{,]\s*)(\d+)(?=\s*:)/g, '$1"$2"'));
    } catch { /* Keep the catalog usable when enrollment data is unavailable. */ }
  }
  const courses = normalize(lessons, counts);
  if (!courses.length) throw Error('当前批次没有可同步的课程。');
  return { profile, courses };
}

async function exchange(code, profile, catalog) {
  let response;
  try {
    response = await fetch('http://127.0.0.1:37652/exchange', {
      method: 'POST', redirect: 'error', credentials: 'omit', signal: AbortSignal.timeout(10000),
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ code, profile, catalog }),
    });
  } catch { throw Error('无法连接桌面端，请先启动 SHIEP 选课助手。'); }
  if (response.status === 401) throw Error('配对码不正确，请核对桌面端当前配对码。');
  if (response.status === 409) throw Error('批次不匹配，请先同步当前批次。');
  if (!response.ok) throw Error('同步失败，请核对扩展版本和课程数据（' + response.status + '）。');
  return response.json();
}

function showCourse(course, batch, code) {
  const item = document.createElement('article');
  item.textContent = [course.name, course.no, course.teacher, 'ID ' + course.id].filter(Boolean).join(' · ');
  const submit = document.createElement('button');
  submit.textContent = '选择此课';
  submit.onclick = async () => {
    if (!submit.classList.contains('confirm')) {
      submit.className = 'confirm';
      submit.textContent = '确认向教务系统提交此课';
      return;
    }
    submit.disabled = true;
    submit.textContent = '正在核对批次…';
    let sent = false;
    try {
      const active = await currentBatch();
      if (active.profile !== batch.profile || active.target.documentIds[0] !== batch.target.documentIds[0]) {
        throw Error('页面已切换，请重新读取清单');
      }
      const latest = await exchange(code, active.profile);
      if (!/^\d{1,20}$/.test(course.id) || !latest.some(c => c.id === course.id && c.no === course.no && c.name === course.name)) {
        throw Error('清单已更新，请重新读取');
      }
      sent = true;
      submit.textContent = '提交中，请保持扩展打开…';
      const result = await pageRequest(active, 'batchOperator.action?profileId=' + active.profile,
        { optype: 'true', operator0: course.id + ':true:0' });
      submit.textContent = classify(result);
    } catch (error) {
      submit.textContent = sent ? '结果未知，请先核对教务课表' : error.message;
    }
  };
  item.append(submit);
  $('items').append(item);
}

async function connect(sync) {
  $('items').replaceChildren();
  const code = $('code').value.trim();
  if (!/^[a-zA-Z0-9]{8}$/.test(code)) return status('请输入桌面端的 8 位配对码。');
  $('sync').disabled = $('read').disabled = true;
  status('正在连接，请保持扩展打开…');
  try {
    const batch = await currentBatch();
    const catalog = sync ? await catalogFor(batch) : undefined;
    const selected = await exchange(code, batch.profile, catalog);
    await chrome.storage.session.set({ code });
    const info = sync ? '已同步 ' + catalog.courses.length + ' 门。' : '';
    status('批次 ' + batch.profile + ' · ' + info + (selected.length ? '请核对课程后逐门提交。' : '请在桌面端预选后读取清单。'));
    selected.forEach(course => showCourse(course, batch, code));
  } catch (error) {
    status(error instanceof SyntaxError ? '课程数据格式异常，请刷新选课页。' : error.message);
  } finally {
    $('sync').disabled = $('read').disabled = false;
  }
}
$('code').value = (await chrome.storage.session.get('code')).code || '';
$('sync').onclick = () => connect(true);
$('read').onclick = () => connect(false);
