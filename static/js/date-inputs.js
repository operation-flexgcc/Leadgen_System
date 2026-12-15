// Calendar values are local calendar components. Never shift them through UTC.
(() => {
  const months = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(" ");
  const toDisplay = value => {
    if (!value) return "";
    const [year, month, day, time] = value.split(/[-T]/);
    return day + " " + months[Number(month) - 1] + ", " + year + (time ? " " + time : "");
  };
  const toNative = text => {
    const parts = text.trim().match(/^(\d{1,2}) ([a-z]{3}), (\d{4})(?: (\d\d:\d\d))?$/i);
    if (!parts) return text;
    const [, day, month, year, time] = parts;
    const number = months.findIndex(m => m.toLowerCase() === month.toLowerCase()) + 1;
    return [year, String(number).padStart(2, "0"), day.padStart(2, "0")].join("-") + (time ? "T" + time : "");
  };

  for (const input of document.querySelectorAll("input[data-picker]")) {
    const picker = document.createElement("input");
    picker.type = input.dataset.picker;
    if (!picker.showPicker || picker.type === "text" || input.readOnly) continue;
    picker.className = "native-picker";
    picker.tabIndex = -1;
    picker.setAttribute("aria-hidden", "true");
    const wrapper = document.createElement("span");
    wrapper.className = "date-picker";
    const button = document.createElement("button");
    button.type = "button";
    button.setAttribute("aria-label", "Choose " + (input.labels[0]?.textContent.replace("*", "").trim() || "date"));
    button.innerHTML = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v5m10-5v5M3 11h18"/></svg>';
    input.before(wrapper);
    wrapper.append(input, button, picker);
    button.addEventListener("click", () => {
      if (input.disabled) return;
      picker.value = toNative(input.value);
      try { picker.showPicker(); } catch { input.focus(); }
    });
    picker.addEventListener("change", () => {
      input.value = toDisplay(picker.value);
      input.dispatchEvent(new Event("change", { bubbles: true }));
    });
    input.addEventListener("change", () => {
      picker.value = toNative(input.value);
      if (picker.value) input.value = toDisplay(picker.value);
    });
  }
})();
