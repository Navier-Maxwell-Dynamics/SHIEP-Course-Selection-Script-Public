export function overlaps(a, b) {
  return a.day === b.day && a.start <= b.end && b.start <= a.end &&
    (!a.weeks.length || !b.weeks.length || a.weeks.some(week => b.weeks.includes(week)));
}

export function conflict(course, selected) {
  return selected.find(other => other.id !== course.id &&
    course.slots.some(a => other.slots.some(b => overlaps(a, b))));
}

export function remaining(course) {
  if (course.capacity == null || course.taken == null) return null;
  return Math.max(0, course.capacity - course.taken);
}

export function weekText(weeks) {
  if (!weeks.length) return '周次待定';
  const ranges = [];
  let first = weeks[0];
  for (const [index, week] of weeks.entries()) {
    if (weeks[index + 1] !== week + 1) {
      ranges.push(first === week ? first : first + '–' + week);
      first = weeks[index + 1];
    }
  }
  return ranges.join(',') + ' 周';
}
