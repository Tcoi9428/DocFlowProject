document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll("[data-revision-files-dialog]").forEach(dialog => {
        const form = dialog.closest("form");
        const opener = form.querySelector("[data-revision-files-open]");
        const extra = dialog.querySelector('[name="file"]');
        const error = dialog.querySelector("[data-revision-files-error]");
        function update() {
            let selected = 0;
            dialog.querySelectorAll("[data-replacement-row]").forEach(row => {
                const checked = row.querySelector("[data-replacement-check]").checked;
                const upload = row.querySelector("[data-replacement-upload]");
                const field = upload.querySelector('input[type="file"]');
                upload.hidden = !checked;
                field.disabled = !checked;
                field.required = checked;
                row.classList.toggle("is-selected", checked);
                if (checked) selected += 1;
            });
            const additional = extra.files.length;
            dialog.querySelector("[data-revision-files-summary]").textContent = `Заменяется: ${selected}. Добавляется: ${additional}.`;
            error.hidden = true;
        }
        opener.addEventListener("click", () => {
            if (!form.querySelector('[name="corrections"]').reportValidity()) return;
            update();
            dialog.showModal();
        });
        dialog.querySelectorAll("[data-revision-files-close]").forEach(button => {
            button.addEventListener("click", () => dialog.close());
        });
        dialog.addEventListener("close", () => opener.focus());
        dialog.addEventListener("change", update);
        form.addEventListener("submit", event => {
            const checked = dialog.querySelectorAll("[data-replacement-check]:checked").length;
            const total = checked + extra.files.length;
            if (!total || total > 20) {
                event.preventDefault();
                if (!dialog.open) dialog.showModal();
                error.textContent = total ? "В одном ответе можно загрузить до 20 файлов." : "Выберите хотя бы один исправленный файл.";
                error.hidden = false;
                return;
            }
            dialog.querySelector('button[type="submit"]').disabled = true;
        });
        update();
    });
});
