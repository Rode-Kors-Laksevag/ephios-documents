document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll('form input[type="file"]').forEach((input) => {
    if (input.form && input.form.enctype !== "multipart/form-data") {
      input.form.enctype = "multipart/form-data";
    }
  });
});
