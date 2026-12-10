document.addEventListener("DOMContentLoaded", () => {
    const editor = document.querySelector("[data-task-editor]");
    if (!editor) return;
    const rows = editor.querySelector("[data-task-rows]");
    const total = editor.querySelector('[name="tasks-TOTAL_FORMS"]');
    const add = editor.querySelector("[data-add-task]");
    function renumber() {
        const items = rows.querySelectorAll("[data-task-row]");
        items.forEach((row, i) => {
            const field = row.querySelector("textarea");
            field.name = `tasks-${i}-text`;
            field.id = `id_tasks-${i}-text`;
            row.querySelector("label").htmlFor = field.id;
            row.querySelector("[data-task-number]").textContent = i + 1;
            row.querySelector("[data-remove-task]").disabled = items.length === 1;
        });
        total.value = items.length;
        add.disabled = items.length >= 100;
    }
    add.addEventListener("click", () => {
        if (rows.children.length >= 100) return;
        rows.append(editor.querySelector("[data-task-template]").content.cloneNode(true));
        renumber();
        rows.lastElementChild.querySelector("textarea").focus();
    });
    rows.addEventListener("click", event => {
        const button = event.target.closest("[data-remove-task]");
        if (!button || rows.children.length <= 1) return;
        const row = button.closest("[data-task-row]");
        if (row.querySelector("textarea").value.trim() && !window.confirm("Удалить эту задачу из плана?")) return;
        row.remove();
        renumber();
    });
    renumber();
});
