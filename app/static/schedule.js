const assignment = document.querySelector("#item_id");
const startField = document.querySelector("#starts_at");
const endField = document.querySelector("#ends_at");
const quickTimes = document.querySelector("#quick-times");

function updateSchedule() {
  const url = new URL(location.href);
  url.searchParams.set("item", assignment.value);
  location.assign(url);
}
assignment.addEventListener("change", updateSchedule);
if (quickTimes) {
  quickTimes.hidden = false;
  const buttons = quickTimes.querySelectorAll("button");
  function markSelection() {
    for (const button of buttons) {
      const match = startField.value === button.dataset.start && endField.value === button.dataset.end;
      button.setAttribute("aria-pressed", String(match));
    }
  }
  for (const button of buttons) {
    button.addEventListener("click", () => {
      startField.value = button.dataset.start;
      endField.value = button.dataset.end;
      markSelection();
    });
  }
  startField.addEventListener("input", markSelection);
  endField.addEventListener("input", markSelection);
  markSelection();
}
