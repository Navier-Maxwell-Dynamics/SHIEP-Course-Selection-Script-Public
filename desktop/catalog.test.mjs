import test from 'node:test';
import assert from 'node:assert/strict';
import { classify, normalize, weeksOf } from './extension/eams.mjs';
import { conflict, remaining, weekText } from './ui/schedule.js';

test('normalize EAMS IDs, teacher arrays and missing seat counts', () => {
  const lesson = { id: 61, name: '电路', teachers: [{ teacherName: '李老师' }, '张老师'],
    arrangeInfo: [{ weekDay: 1, startUnit: 1, endUnit: 2, weekState: '0101' }] };
  const courses = normalize([lesson, lesson, {}, null], { 61: { sc: '15', lc: 20 } });
  assert.equal(courses.length, 1);
  assert.equal(courses[0].id, '61');
  assert.equal(courses[0].teacher, '李老师、张老师');
  assert.deepEqual(courses[0].slots[0].weeks, [1, 3]);
  assert.equal(remaining(courses[0]), 5);
  assert.equal(remaining(normalize([lesson], {})[0]), null);
});

test('conflicts include the shared last period but exclude alternating weeks and self', () => {
  const slot = { day: 3, start: 2, end: 4, weeks: weeksOf({ weekStateDigest: '1-8单' }) };
  const course = { id: '1', slots: [slot] };
  const other = { id: '2', slots: [{ ...slot, start: 4, weeks: weeksOf({ weekStateDigest: '1-8双' }) }] };
  assert.equal(conflict(course, [course, other]), undefined);
  other.slots[0].weeks.push(7);
  assert.equal(conflict(course, [other]), other);
  assert.equal(weekText([1, 2, 3, 5]), '1–3,5 周');
});

test('a login page or ambiguous response cannot confirm registration', () => {
  assert.match(classify('<html>登录</html>'), /结果未知/);
  assert.match(classify('操作失败：已满'), /未选上/);
  assert.match(classify('操作成功'), /返回成功/);
});
