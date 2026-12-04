(() => {
  const $ = (selector) => document.querySelector(selector);
  const serviceAddress = $("#service-address");
  const connectionDot = $("#connection-dot");
  const itemsBody = $("#items-body");
  const dialog = $("#item-dialog");
  const itemForm = $("#item-form");
  const toast = $("#toast");
  let items = [];
  let toastTimer;

  serviceAddress.textContent = window.location.origin;

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(result.message || `Request failed (${response.status})`);
    }
    return result;
  }

  function notify(message, isError = false) {
    toast.textContent = message;
    toast.classList.toggle("error", isError);
    toast.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("show"), 3200);
  }

  function setValue(id, text, state) {
    const element = $(id);
    element.textContent = text;
    element.classList.remove("good", "bad", "neutral");
    if (state) element.classList.add(state);
  }

  async function refreshHealth(showError = false) {
    try {
      const health = await api("/api/health");
      connectionDot.classList.add("online");
      connectionDot.classList.remove("offline");
      setValue("#service-status", "Online", "good");
      $("#service-foot").textContent = "API responding normally";
      $("#reader-status").textContent = health.reader_ip || "--";
      setValue(
        "#gpo1-status",
        health.relay_state === null ? "Unknown" : health.relay_state ? "ON" : "OFF",
        health.relay_state === null ? "neutral" : health.relay_state ? "bad" : "good"
      );
      const idleState = health.no_tag_state;
      setValue(
        "#gpo4-status",
        idleState === null || idleState === undefined ? "Unknown" : idleState ? "ON" : "OFF",
        idleState === null || idleState === undefined ? "neutral" : idleState ? "good" : "neutral"
      );
      const mode = health.identification?.mode || "normal";
      $("#mode-status").textContent = mode === "identification" ? "Identification" : "Normal gate";
      $("#mode-foot").textContent = health.identification?.current_epc
        ? `Current EPC: ${health.identification.current_epc}`
        : "RFID handling mode";
      $("#last-updated").textContent = new Date().toLocaleTimeString();
      return health;
    } catch (error) {
      connectionDot.classList.remove("online");
      connectionDot.classList.add("offline");
      setValue("#service-status", "Offline", "bad");
      $("#service-foot").textContent = "Unable to reach Flask service";
      if (showError) notify(error.message, true);
      return null;
    }
  }

  function appendCell(row, text, className = "") {
    const cell = document.createElement("td");
    if (className) cell.className = className;
    cell.textContent = text;
    row.append(cell);
    return cell;
  }

  function renderItems() {
    itemsBody.replaceChildren();
    $("#item-count").textContent = String(items.length);
    $("#select-all").checked = false;

    if (!items.length) {
      const row = document.createElement("tr");
      const cell = document.createElement("td");
      cell.colSpan = 7;
      cell.className = "empty-state";
      cell.textContent = "No items found. Add an item to get started.";
      row.append(cell);
      itemsBody.append(row);
      updateSelection();
      return;
    }

    for (const item of items) {
      const row = document.createElement("tr");
      const selectCell = document.createElement("td");
      selectCell.className = "select-column";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.className = "item-select";
      checkbox.dataset.itemId = item.item_id;
      checkbox.setAttribute("aria-label", `Select ${item.item_name || item.item_id}`);
      checkbox.addEventListener("change", updateSelection);
      selectCell.append(checkbox);
      row.append(selectCell);

      appendCell(row, String(item.item_id ?? ""));
      appendCell(row, item.item_name || "Unnamed item", "item-name-cell");
      appendCell(row, item.epc || "--", "epc-cell");

      const reusable = appendCell(row, "");
      reusable.append(makePill(item.reusable ? "Yes" : "No", item.reusable ? "pill-yes" : ""));
      const whitelisted = appendCell(row, "");
      whitelisted.append(makePill(item.whitelisted ? "Yes" : "No", item.whitelisted ? "pill-yes" : ""));

      const editCell = document.createElement("td");
      const editButton = document.createElement("button");
      editButton.type = "button";
      editButton.className = "row-edit";
      editButton.textContent = "Edit";
      editButton.addEventListener("click", () => openItemDialog(item));
      editCell.append(editButton);
      row.append(editCell);
      itemsBody.append(row);
    }
    updateSelection();
  }

  function makePill(text, extraClass = "") {
    const pill = document.createElement("span");
    pill.className = `pill ${extraClass}`.trim();
    pill.textContent = text;
    return pill;
  }

  async function refreshItems(showError = false) {
    try {
      const response = await api("/api/master/items");
      items = Array.isArray(response.items) ? response.items : [];
      renderItems();
      return true;
    } catch (error) {
      if (showError) notify(error.message, true);
      itemsBody.innerHTML = '<tr><td colspan="7" class="empty-state">Could not load items.</td></tr>';
      return false;
    }
  }

  async function refreshAll(showError = true) {
    const health = await refreshHealth(showError);
    const loaded = await refreshItems(showError);
    if (health && loaded) notify("Dashboard refreshed.");
  }

  function selectedIds() {
    return [...document.querySelectorAll(".item-select:checked")]
      .map((checkbox) => Number(checkbox.dataset.itemId));
  }

  function updateSelection() {
    const ids = selectedIds();
    const count = ids.length;
    $("#selection-hint").textContent = count
      ? `${count} item${count === 1 ? "" : "s"} selected`
      : "Select items to use bulk actions.";
    $("#pos-button").disabled = count === 0;
    $("#delete-button").disabled = count === 0;
    const allBoxes = [...document.querySelectorAll(".item-select")];
    $("#select-all").checked = allBoxes.length > 0 && count === allBoxes.length;
  }

  function openItemDialog(item = null) {
    itemForm.reset();
    $("#dialog-title").textContent = item ? "Edit item" : "Add item";
    $("#item-original-id").value = item ? String(item.item_id) : "";
    $("#item-id").value = item ? item.item_id : "";
    $("#item-id").disabled = Boolean(item);
    $("#item-name").value = item?.item_name || "";
    $("#item-epc").value = item?.epc || "";
    $("#item-reusable").checked = Boolean(item?.reusable);
    $("#item-whitelisted").checked = Boolean(item?.whitelisted);
    dialog.showModal();
  }

  async function saveItem(event) {
    event.preventDefault();
    const item = {
      item_id: Number($("#item-id").value),
      item_name: $("#item-name").value.trim(),
      epc: $("#item-epc").value.trim().toUpperCase(),
      reusable: $("#item-reusable").checked,
      whitelisted: $("#item-whitelisted").checked,
    };
    if (!Number.isInteger(item.item_id) || !item.item_name || !item.epc) {
      notify("Enter a valid ID, item name, and EPC.", true);
      return;
    }
    try {
      await api("/api/master/items", {
        method: "POST",
        body: JSON.stringify(item),
      });
      dialog.close();
      await refreshItems();
      notify("Item saved.");
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function sendMode(path, message) {
    try {
      await api(path, { method: "POST", body: "{}" });
      await refreshHealth();
      notify(message);
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function checkEpc(event) {
    event.preventDefault();
    const epc = $("#check-epc").value.trim().toUpperCase();
    if (!epc) return notify("Enter an EPC to check.", true);
    try {
      const result = await api("/api/rfid/check", {
        method: "POST",
        body: JSON.stringify({ epc }),
      });
      const output = $("#check-result");
      output.hidden = false;
      output.dataset.alarm = String(Boolean(result.alarm));
      if (!result.found) {
        output.textContent = `${epc} is not in the item master. Alarm decision: OFF. This check does not switch the relay.`;
      } else {
        const name = result.item?.item_name || "Item found";
        output.textContent = `${name} (${epc}) - alarm decision: ${result.alarm ? "ON" : "OFF"}. This check does not switch the relay.`;
      }
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function whitelistSelected() {
    const item_ids = selectedIds();
    if (!item_ids.length) return;
    try {
      await api("/api/pos/transaction", {
        method: "POST",
        body: JSON.stringify({ item_ids }),
      });
      await refreshItems();
      notify(`POS update applied to ${item_ids.length} item(s).`);
    } catch (error) {
      notify(error.message, true);
    }
  }

  async function deleteSelected() {
    const item_ids = selectedIds();
    if (!item_ids.length) return;
    if (!window.confirm(`Delete ${item_ids.length} selected item(s)?`)) return;
    try {
      await api("/api/master/items", {
        method: "DELETE",
        body: JSON.stringify({ item_ids }),
      });
      await refreshItems();
      notify(`Deleted ${item_ids.length} item(s).`);
    } catch (error) {
      notify(error.message, true);
    }
  }

  $("#refresh-button").addEventListener("click", () => refreshAll(true));
  $("#refresh-items-button").addEventListener("click", () => refreshItems(true));
  $("#normal-mode-button").addEventListener("click", () => sendMode("/api/identification/stop", "Normal gate mode active."));
  $("#identification-mode-button").addEventListener("click", () => sendMode("/api/identification/start", "Identification mode started."));
  $("#epc-check-form").addEventListener("submit", checkEpc);
  $("#add-item-button").addEventListener("click", () => openItemDialog());
  $("#close-dialog").addEventListener("click", () => dialog.close());
  $("#cancel-dialog").addEventListener("click", () => dialog.close());
  itemForm.addEventListener("submit", saveItem);
  $("#select-all").addEventListener("change", (event) => {
    document.querySelectorAll(".item-select").forEach((checkbox) => {
      checkbox.checked = event.target.checked;
    });
    updateSelection();
  });
  $("#pos-button").addEventListener("click", whitelistSelected);
  $("#delete-button").addEventListener("click", deleteSelected);

  refreshAll(false);
  setInterval(() => refreshHealth(false), 2000);
  setInterval(() => refreshItems(false), 10000);
})();
