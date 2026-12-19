// Prevent accidental letters in digit-only inputs.
// Server-side validators remain the security boundary, including pasted/autofilled data.
document.addEventListener("beforeinput", (event) => {
  const field = event.target;
  if (!event.data || event.isComposing || !(field instanceof HTMLInputElement)) return;
  if (field.dataset.digits && /[^0-9]/.test(event.data)) event.preventDefault();
});

const phone = document.querySelector("input[data-phone]");
if (phone) {
  const hint = document.getElementById("phone-hint");
  const help = hint.textContent;
  function checkPhone(format) {
    const raw = phone.value.trim();
    const compact = raw.replace(/[ ()\u00a0\u202f-]/g, "");
    const match = /^(?:\+7|7|8)?([3489][0-9]{2})([0-9]{3})([0-9]{2})([0-9]{2})$/.exec(compact);
    const error = raw && !match ? "Проверьте номер. Пример — +7 (999) 123-45-67" : "";
    phone.setCustomValidity(error);
    phone.setAttribute("aria-invalid", String(Boolean(error)));
    hint.textContent = error || help;
    if (format && match) {
      phone.value = "+7 (" + match[1] + ") " + match[2] + "-" + match[3] + "-" + match[4];
    }
  }
  phone.addEventListener("input", () => checkPhone(false));
  phone.addEventListener("blur", () => checkPhone(true));
  checkPhone(true);
}
