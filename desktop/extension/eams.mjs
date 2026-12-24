export function weeksOf(slot) {
  const weeks = new Set();
  for (const [index, flag] of [...String(slot.weekState || '')].entries()) {
    if (index > 0 && index <= 100 && flag === '1') weeks.add(index);
  }
  if (!weeks.size) {
    for (const part of String(slot.weekStateDigest || '').replaceAll('周', '').split(/[,，;；\s]+/)) {
      const match = part.match(/^(\d+)(?:[-~—](\d+))?([单双])?$/);
      if (!match) continue;
      const [, start, end = start, parity] = match;
      for (let week = Number(start); week <= Number(end) && week <= 100; week++) {
        if (week && (!parity || (week % 2 === 1) === (parity === '单'))) weeks.add(week);
      }
    }
  }
  return [...weeks].sort((a, b) => a - b);
}

function number(value) {
  return /^\d{1,9}$/.test(String(value)) ? Number(value) : null;
}

function labels(value) {
  return [value].flat().map(item => typeof item === 'object'
    ? item?.name ?? item?.teacherName ?? item?.text : item).filter(Boolean).join('、');
}

export function normalize(lessons, counts) {
  const courses = new Map();
  for (const raw of lessons) {
    const id = String(raw?.id);
    if (!/^\d{1,20}$/.test(id) || !raw.name || courses.has(id)) continue;
    const slots = [];
    for (const item of Array.isArray(raw.arrangeInfo) ? raw.arrangeInfo : []) {
      if (!item) continue;
      const day = number(item.weekDay);
      const start = number(item.startUnit);
      const end = number(item.endUnit);
      if (day && day <= 7 && start && start <= end && end <= 13) {
        slots.push({ day, start, end, weeks: weeksOf(item), room: labels(item.rooms) });
      }
    }
    const info = counts?.[id] ?? raw;
    courses.set(id, {
      id, slots, name: String(raw.name).trim(), no: String(raw.no ?? ''),
      teacher: labels(raw.teachers), credits: String(raw.credits ?? ''),
      taken: number(info.sc), capacity: number(info.lc),
    });
  }
  return [...courses.values()];
}

export function classify(text) {
  if (/已经选过|已选过该课/.test(text)) return '系统提示已经选过';
  if (/错误|失败|上限|已满|已达|冲突|过快|不开放|未成功|不成功|error|fail/i.test(text)) {
    return '未选上，请在教务页面查看原因';
  }
  if (/选课成功|操作成功/.test(text)) return '系统返回成功，请核对课表';
  return '结果未知，请先核对教务课表';
}
