// Prevent accidental letters in digit-only and telephone inputs.
// Server-side validators remain the security boundary, including pasted/autofilled data.
document.addEventListener("beforeinput", (event) => {
  const field = event.target;
  if (!event.data || event.isComposing || !(field instanceof HTMLInputElement)) return;
  if (field.dataset.digits && /[^0-9]/.test(event.data)) event.preventDefault();
  if (field.dataset.phone && /[^+0-9]/.test(event.data)) event.preventDefault();
});
