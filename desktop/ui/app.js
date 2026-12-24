import { conflict, remaining, weekText } from './schedule.js';

const $ = id => document.getElementById(id);
const invoke = window.__TAURI__.core.invoke;
const days = ['日', '一', '二', '三', '四', '五', '六', '日'];
for (let i = 1; i <= 7; i++) $('day').add(new Option('星期' + days[i], i));

// Examples live only in the webview. They never enter the extension bridge.
const examples = [
  ['电路原理', '陈老师', 'EE201', 4, 1, 1, 3, '一教 302', 42, 60],
  ['高等数学 A', '李老师', 'MA101', 5, 2, 3, 4, '二教 105', 79, 80],
  ['大学物理实验', '张老师', 'PH120', 1.5, 1, 3, 5, '实验楼 201', 32, 32],
  ['电力系统分析', '周老师', 'EE305', 3, 4, 6, 8, '一教 403', 48, 60],
  ['程序设计基础', '刘老师', 'CS110', 3, 5, 1, 2, '计算中心 3', 25, 50],
  ['工程经济学', '王老师', 'EC211', 2, 3, 8, 9, '三教 102', null, null],
].map(([name, teacher, no, credits, day, start, end, room, taken, capacity], i) => ({
  name, teacher, no, credits, taken, capacity, id: 'demo' + i,
  slots: [{ day, start, end, room, weeks: Array.from({ length: 16 }, (_, k) => k + 1) }],
}));

let courses = examples;
let selected = new Set();
let revision = null;
let listOnly = false;
let limit = 50;
let saving = false;
let timer;
function toast(text) {
  $('toast').textContent = text;
  $('toast').hidden = false;
  clearTimeout(timer);
  timer = setTimeout(() => $('toast').hidden = true, 3000);
}

function element(tag, text, className = '') {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

async function toggle(id) {
  if (saving) return;
  const next = new Set(selected);
  if (next.has(id)) next.delete(id);
  else next.add(id);
  const before = revision;
  saving = true;
  try {
    if (courses !== examples) await invoke('select', { revision, ids: [...next] });
    if (before === revision) selected = next;
    render();
  } catch (error) {
    toast(String(error));
  } finally {
    saving = false;
  }
}

function row(course, clash) {
  const article = element('article', '');
  const title = element('div', '');
  title.append(element('h2', course.name), element('small', [course.no, course.teacher || '教师待定',
    course.credits && course.credits + ' 学分'].filter(Boolean).join('  ·  ')));
  if (clash) title.append(element('small', '与「' + clash.name + '」冲突', 'warning'));
  const time = element('div', '', 'time');
  if (!course.slots.length) time.append('时间待定');
  for (const slot of course.slots) {
    time.append(element('div', '周' + days[slot.day] + '  第 ' + slot.start + '–' + slot.end + ' 节'),
      element('small', [weekText(slot.weeks), slot.room].filter(Boolean).join('  ·  ')));
  }
  const left = remaining(course);
  const seats = element('div', left == null ? '余量未知' : left ? '余 ' + left + ' 人' : '已满', left ? 'seats' : 'muted');
  if (left != null) seats.append(element('small', course.taken + ' / ' + course.capacity));
  const added = selected.has(course.id);
  const button = element('button', added ? '移除' : '＋ 预选', added ? 'remove' : 'add');
  button.onclick = () => toggle(course.id);
  article.append(title, time, seats, button);
  return article;
}

function render() {
  const picked = courses.filter(c => selected.has(c.id));
  const query = $('search').value.trim().toLowerCase();
  const day = Number($('day').value);
  const matching = courses.filter(c => (!listOnly || selected.has(c.id)) &&
    (!query || [c.name, c.teacher, c.no, c.id].join(' ').toLowerCase().includes(query)) &&
    (!day || c.slots.some(s => s.day === day)) && (!$('available').checked || remaining(c) > 0) &&
    (!$('compatible').checked || !conflict(c, picked)));
  $('count').textContent = picked.length;
  $('all').setAttribute('aria-pressed', !listOnly);
  $('list').setAttribute('aria-pressed', listOnly);
  const total = picked.reduce((sum, c) => sum + (Number(c.credits) || 0), 0);
  $('summary').textContent = matching.length + ' 门课程     /     已预选 ' + picked.length + ' 门  ·  ' +
    Number(total.toFixed(2)) + ' 学分';
  const rows = matching.slice(0, limit).map(c => row(c, conflict(c, picked)));
  if (!rows.length) rows.push(element('p', listOnly && !picked.length ? '在全部课程中点击「＋ 预选」加入清单' : '没有符合筛选条件的课程', 'empty'));
  $('catalog').replaceChildren(...rows);
  $('more').hidden = matching.length <= limit;
}

function switchView(list) {
  listOnly = list;
  $('search').value = $('day').value = '';
  $('available').checked = $('compatible').checked = false;
  limit = 50;
  render();
}
$('help').onclick = () => $('guide').showModal();
$('pair').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('code').textContent);
    toast('配对码已复制');
  } catch { toast('请手动输入右上角配对码'); }
};
$('all').onclick = () => switchView(false);
$('list').onclick = () => switchView(true);
$('more').onclick = () => { limit += 50; render(); };
document.querySelector('.toolbar').oninput = () => { limit = 50; render(); };

async function poll() {
  try {
    const data = await invoke('snapshot', { revision });
    if (!data) return;
    revision = data.revision;
    $('code').textContent = data.code || '端口占用';
    $('pair').disabled = !data.code;
    courses = data.catalog?.courses ?? examples;
    selected = new Set(data.selected);
    $('status').textContent = data.catalog
      ? '批次 ' + data.catalog.profile + '   ·   ' + new Date().toLocaleTimeString() + ' 同步   ·   请在扩展中读取清单并确认选课'
      : '离线演示  ·  示例课程仅供试用。' + (data.code ? '在浏览器扩展中同步真实批次。' : '请关闭占用 37652 端口的程序后重启。');
    switchView(false);
  } catch { $('status').textContent = '连接桌面端失败，请重启应用'; }
  finally { setTimeout(poll, 1000); }
}
poll();
