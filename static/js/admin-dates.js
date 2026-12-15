// Django's calendar formats abbreviated months but only parses numeric ones.
// Preselect the displayed day before its standard click handler opens the popup.
document.addEventListener("click", event => {
  const shortcuts = window.DateTimeShortcuts;
  const link = event.target.closest("a[id^=calendarlink]");
  if (!shortcuts || !link) return;
  const index = link.id.slice(shortcuts.calendarLinkName.length);
  const value = shortcuts.calendarInputs[index]?.value;
  const parts = value?.match(/^(\d{1,2}) ([A-Za-z]{3}), (\d{4})$/);
  if (!parts) return;
  const [, day, month, year] = parts;
  const number = window.CalendarNamespace.monthsOfYearAbbrev.indexOf(month);
  if (number < 0) return;
  const selected = new Date(Date.UTC(Number(year), number, Number(day)));
  if (selected.getUTCMonth() === number) {
    shortcuts.calendars[index].drawDate(number + 1, Number(year), selected);
  }
}, true);
