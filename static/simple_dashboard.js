(() => {
  const $ = (selector) => document.querySelector(selector);
  const tabs = [...document.querySelectorAll(".tab")];
  const views = [...document.querySelectorAll(".view")];
  const fileInput = $("#spreadsheet");
  const importButton = $("#import-button");
  const cancelFileButton = $("#cancel-file");
  const itemsBody = $("#items-body");
  const consoleElement = $("#scan-console");
  const toast = $("#toast");
  let toastTimer;
  let currentView = "import-view";

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.message || `Request failed (${response.status})`);
    return result;
  }

  function notify(message, error = false) {
    toast.textContent = message;
    toast.classList.toggle("error", error);
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("show"), 3200);
  }

  function activateView(viewId) {
    currentView = viewId;
    tabs.forEach((tab) => tab.classList.toggle("active", tab.dataset.view === viewId));
    views.forEach((view) => view.classList.toggle("active", view.id === viewId));
    if (viewId === "items-view") refreshItems();
    if (viewId === "scans-view") refreshScans();
  }

  tabs.forEach((tab) => tab.addEventListener("click", () => activateView(tab.dataset.view)));
  $("#view-items-button").addEventListener("click", () => activateView("items-view"));

  async function refreshHealth() {
    const dot = $("#service-dot");
    const label = $("#service-label");
    try {
      await api("/api/health");
      dot.classList.add("online");
      dot.classList.remove("offline");
      label.textContent = "Service connected";
    } catch (_error) {
      dot.classList.remove("online");
      dot.classList.add("offline");
      label.textContent = "Service offline";
    }
  }

  function pill(value) {
    const tag = document.createElement("span");
    tag.className = `pill${value ? " yes" : ""}`;
    tag.textContent = value ? "Yes" : "No";
    return tag;
  }

  async function refreshItems() {
    try {
      const result = await api("/api/master/items");
      const rows = Array.isArray(result.items) ? result.items : [];
      $("#item-count").textContent = String(rows.length);
      itemsBody.replaceChildren();

      if (!rows.length) {
        const row = document.createElement("tr");
        const cell = document.createElement("td");
        cell.colSpan = 6;
        cell.className = "empty";
        cell.textContent = "No item records found in the JSON item master.";
        row.append(cell);
        itemsBody.append(row);
        return;
      }

      for (const item of rows) {
        const row = document.createElement("tr");
        const name = document.createElement("td");
        name.textContent = item.item_name || "";
        const epc = document.createElement("td");
        epc.className = "epc-cell";
        epc.textContent = item.epc || "";
        const barcode = document.createElement("td");
        barcode.textContent = item.barcode_number || "";
        const reusable = document.createElement("td");
        reusable.append(pill(Boolean(item.reusable)));
        const whitelisted = document.createElement("td");
        whitelisted.append(pill(Boolean(item.whitelisted)));
        const tagStatus = document.createElement("td");
        tagStatus.textContent = item.tag_status || "active";
        row.append(name, epc, barcode, reusable, whitelisted, tagStatus);
        itemsBody.append(row);
      }
    } catch (error) {
      notify(error.message, true);
      itemsBody.innerHTML = '<tr><td colspan="6" class="empty">Could not load item data.</td></tr>';
    }
  }

  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    $("#file-name").textContent = file ? file.name : "No file selected";
    importButton.disabled = !file;
    cancelFileButton.disabled = !file;
    $("#import-result").hidden = true;
  });

  cancelFileButton.addEventListener("click", () => {
    fileInput.value = "";
    $("#file-name").textContent = "No file selected";
    importButton.disabled = true;
    cancelFileButton.disabled = true;
    $("#import-result").hidden = true;
    notify("Selected file cancelled.");
  });

  $("#import-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const file = fileInput.files[0];
    if (!file) return;

    const formData = new FormData();
    formData.append("file", file);
    importButton.disabled = true;
    cancelFileButton.disabled = true;
    importButton.textContent = "Importing...";

    try {
      const result = await api("/api/master/items/import", {
        method: "POST",
        body: formData,
      });

      const summary = $("#import-result");
      summary.hidden = false;
      summary.textContent = `Import complete: ${result.created || 0} created, ${result.updated || 0} updated, ${result.failed_count || 0} invalid row(s).`;
      if (result.failed_rows?.length) {
        const rows = result.failed_rows.slice(0, 5).map((failure) => `Row ${failure.row}: ${failure.message}`);
        summary.textContent += ` ${rows.join("; ")}`;
      }
      notify("Item data imported.");
      await refreshItems();
      activateView("items-view");
    } catch (error) {
      notify(error.message, true);
    } finally {
      importButton.disabled = !fileInput.files.length;
      cancelFileButton.disabled = !fileInput.files.length;
      importButton.textContent = "Import items";
    }
  });

  function renderEvents(events) {
    consoleElement.replaceChildren();
    if (!events.length) {
      const empty = document.createElement("div");
      empty.className = "console-muted";
      empty.textContent = "Waiting for the first tag detection...";
      consoleElement.append(empty);
      return;
    }

    for (const event of [...events].reverse()) {
      const line = document.createElement("div");
      line.className = "console-line";
      const time = document.createElement("span");
      time.className = "console-time";
      time.textContent = `[${event.time || "--:--:--"}]`;

      const message = document.createElement("span");
      message.className = "console-message";
      const tag = document.createElement("span");
      tag.className = "event-tag";
      tag.textContent = `TAG ${event.found ? "DETECTED" : "UNKNOWN"}`;
      const alarm = document.createElement("span");
      alarm.className = event.alarm ? "event-alarm" : "event-safe";
      alarm.textContent = event.alarm ? "ALARM ON" : "ALARM OFF";
      message.append(
        tag,
        document.createTextNode(` | EPC ${event.epc} | ${event.item_name} | `),
        alarm,
        document.createTextNode(` | ${event.mode}`),
      );
      line.append(time, message);
      consoleElement.append(line);
    }
    consoleElement.scrollTop = consoleElement.scrollHeight;
  }

  async function refreshScans() {
    try {
      const result = await api("/api/rfid/events?limit=150");
      renderEvents(Array.isArray(result.events) ? result.events : []);
    } catch (error) {
      consoleElement.textContent = `Could not load scan results: ${error.message}`;
    }
  }

  $("#reload-items").addEventListener("click", refreshItems);
  refreshHealth();
  refreshItems();
  refreshScans();
  setInterval(refreshHealth, 3000);
  setInterval(() => {
    if (currentView === "scans-view") refreshScans();
  }, 1000);
})();
