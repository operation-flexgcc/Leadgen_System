(() => {
  const status = document.querySelector(".crm-editor [name=status]");
  if (!status) return;
  const updateFields = () => {
    for (const input of status.form.querySelectorAll("[data-for-status]")) {
      const hidden = status.value !== input.dataset.forStatus;
      input.closest(".field").hidden = hidden;
      input.disabled = hidden;
    }
  };
  status.addEventListener("change", updateFields);
  updateFields();
})();
