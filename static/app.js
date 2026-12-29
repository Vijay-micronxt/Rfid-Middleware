(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const page = document.body.dataset.page;

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const contentType = response.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await response.json() : await response.text();
    if (!response.ok) throw new Error(data?.message || `Request failed (${response.status})`);
    return data;
  }

  function toast(message, isError = false) {
    const container = $("#toast-container");
    if (!container || !window.bootstrap) return;
    const node = document.createElement("div");
    node.className = `toast align-items-center ${isError ? "text-bg-danger" : "text-bg-dark"}`;
    node.setAttribute("role", "status");
    node.innerHTML = '<div class="d-flex"><div class="toast-body"></div><button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast" aria-label="Close"></button></div>';
    $(".toast-body", node).textContent = message;
    container.append(node);
    const instance = new bootstrap.Toast(node, { delay: 4200 });
    instance.show();
    node.addEventListener("hidden.bs.toast", () => node.remove());
  }

  function decisionBadge(decision) {
    const span = document.createElement("span");
    const value = decision || "UNKNOWN";
    span.className = `decision-badge decision-${value.toLowerCase()}`;
    span.textContent = value;
    return span;
  }

  function boolPill(value) {
    const span = document.createElement("span");
    span.className = `pill${value ? " yes" : ""}`;
    span.textContent = value ? "Yes" : "No";
    return span;
  }

  function formatDateTime(event) {
    if (event.timestamp) return new Date(event.timestamp * 1000).toLocaleString();
    return event.time || "—";
  }

  const emptyItemsBanner = $("#empty-items-notice");
  let lastEmptyItemsNotice = null;
  $("#empty-items-dismiss").addEventListener("click", () => { emptyItemsBanner.hidden = true; });

  function updateEmptyItemsNotice(notice) {
    if (!notice) {
      emptyItemsBanner.hidden = true;
      lastEmptyItemsNotice = null;
    } else if (notice.id !== lastEmptyItemsNotice) {
      lastEmptyItemsNotice = notice.id;
      emptyItemsBanner.hidden = false;
      $("#empty-items-notice-message").textContent = notice.message;
    }
  }

  let readerLossModalShown = false;
  const credentialsDialog = $("#reader-credentials-dialog");
  let shownCredentialsMessage = null;
  let arrivingAtCredentials = page === "reader" && window.location.hash === "#reader-ip";
  $("#credentials-setup").addEventListener("click", (event) => {
    if (page === "reader") {
      event.preventDefault();
      credentialsDialog.close();
      $("#reader-ip").focus();
    }
  });

  function showCredentialsWarning(message) {
    shownCredentialsMessage = message;
    $("#reader-credentials-message").textContent = message;
    if (!credentialsDialog.open) credentialsDialog.showModal();
  }

  function isCredentialsError(message) {
    return message === "Check for credentials" || message === "can't connect check the reader credentials";
  }

  function handleConnectError(error) {
    if (isCredentialsError(error.message)) showCredentialsWarning(error.message);
    else toast(error.message, true);
  }

  async function updateReaderChip() {
    const chip = $("#global-reader-state");
    if (!chip) return;
    try {
      const result = await api("/api/reader/status");
      updateEmptyItemsNotice(result.empty_items_notice);
      if (arrivingAtCredentials) {
        arrivingAtCredentials = false;
        shownCredentialsMessage = result.connect_error;
        $("#reader-ip").focus();
        window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
      }
      if (result.connect_error) {
        if (shownCredentialsMessage !== result.connect_error) showCredentialsWarning(result.connect_error);
      } else {
        shownCredentialsMessage = null;
        if (credentialsDialog.open) credentialsDialog.close();
      }
      const readerLossModalElement = $("#reader-loss-modal");
      if (result.connection_lost && !readerLossModalShown && readerLossModalElement) {
        readerLossModalShown = true;
        const internetLossModalElement = $("#internet-loss-modal");
        if (internetLossModalElement) {
          internetLossModalShown = false;
          bootstrap.Modal.getInstance(internetLossModalElement)?.hide();
        }
        bootstrap.Modal.getOrCreateInstance(readerLossModalElement, { backdrop: "static", keyboard: false }).show();
      } else if (!result.connection_lost) {
        readerLossModalShown = false;
        if (readerLossModalElement) bootstrap.Modal.getInstance(readerLossModalElement)?.hide();
      }
      chip.classList.toggle("is-online", result.connected);
      chip.classList.toggle("is-offline", !result.connected);
      $("span:last-child", chip).textContent = result.connected ? (result.reading ? "Reader reading" : "Reader connected") : "Reader disconnected";
      const readerPageStatus = $("#reader-page-status");
      if (readerPageStatus) {
        readerPageStatus.innerHTML = `<i class="status-dot ${result.connected ? "online" : "offline"}"></i> ${!result.connected ? "Disconnected" : (result.reading ? "Reading" : "Connected")}`;
      }
      const readingState = $("#reading-state");
      if (readingState) {
        readingState.innerHTML = `<i class="status-dot ${result.reading ? "online" : "offline"}"></i> ${result.reading ? "READING" : "STOPPED"}`;
        $("#reading-hint").textContent = result.start_error || (result.reading ? "Reader inventory is running. Tag events appear below." : (result.connected ? "Click Start reading to resume scanning." : "Scanning starts when the reader connects."));
      }
      if ($("#reader-detail-ip")) $("#reader-detail-ip").textContent = result.reader_ip;
      if ($("#middleware-ip")) $("#middleware-ip").value = result.middleware_ip || "";
      if ($("#reader-detail-callback")) $("#reader-detail-callback").textContent = result.rfid_endpoint || "Unavailable";
      const dashReader = $("#dash-reader");
      if (dashReader) {
        dashReader.textContent = result.connected ? "Connected" : "Offline";
        $("#dash-reading").textContent = result.reading ? "Inventory running" : "Inventory stopped";
      }
    } catch (_) {
      chip.classList.add("is-offline");
      $("span:last-child", chip).textContent = "Backend unavailable";
    }
  }

  let internetLossModalShown = false;
  async function updateInternetStatus() {
    const modalElement = $("#internet-loss-modal");
    if (!modalElement) return;
    try {
      const result = await api("/api/internet/status");
      if (result.internet_available) {
        internetLossModalShown = false;
        bootstrap.Modal.getInstance(modalElement)?.hide();
      } else if (!internetLossModalShown && !readerLossModalShown) {
        internetLossModalShown = true;
        bootstrap.Modal.getOrCreateInstance(modalElement, { backdrop: "static", keyboard: false }).show();
      }
    } catch (_) {
      // A local middleware request failure is not enough to claim internet loss.
    }
  }

  function updateClock() {
    const clock = $("#topbar-clock");
    if (clock) clock.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  async function refreshDashboard() {
    const summary = await api("/api/dashboard/summary");
    $("#dash-items").textContent = summary.active_items;
    $("#dash-tags").textContent = summary.tags_detected;
    $("#dash-allowed").textContent = summary.allowed;
    $("#dash-alarms").textContent = summary.alarms;
    const body = $("#dashboard-events");
    body.replaceChildren();
    if (!summary.recent_events.length) {
      const row = document.createElement("tr");
      row.innerHTML = '<td colspan="4" class="empty-cell">No RFID events recorded yet.</td>';
      body.append(row);
      return;
    }
    for (const event of summary.recent_events) {
      const row = document.createElement("tr");
      const time = document.createElement("td"); time.textContent = formatDateTime(event);
      const epc = document.createElement("td"); epc.className = "epc-text"; epc.textContent = event.epc || "—";
      const name = document.createElement("td"); name.textContent = event.found ? event.item_name : "UNKNOWN ITEM";
      const decision = document.createElement("td"); decision.append(decisionBadge(event.decision));
      row.append(time, epc, name, decision); body.append(row);
    }
  }

  let itemRows = [];
  function renderItems() {
    const body = $("#items-table-body");
    if (!body) return;
    const query = $("#item-search").value.trim().toLowerCase();
    const reusableFilter = $("#filter-reusable").value;
    const whitelistFilter = $("#filter-whitelisted").value;
    const filtered = itemRows.filter((item) => {
      const matchesQuery = [item.item_name, item.epc, item.barcode_number].some((value) => String(value || "").toLowerCase().includes(query));
      const matchesReusable = reusableFilter === "" || String(Boolean(item.reusable)) === reusableFilter;
      const matchesWhitelist = whitelistFilter === "" || String(Boolean(item.whitelisted)) === whitelistFilter;
      return matchesQuery && matchesReusable && matchesWhitelist;
    });
    body.replaceChildren();
    if (!filtered.length) {
      const row = document.createElement("tr"); row.innerHTML = '<td colspan="6" class="empty-cell">No matching items.</td>'; body.append(row);
    }
    for (const item of filtered) {
      const row = document.createElement("tr");
      const name = document.createElement("td"); name.textContent = item.item_name || "";
      const epc = document.createElement("td"); epc.className = "epc-text"; epc.textContent = item.epc || "";
      const barcode = document.createElement("td"); barcode.textContent = item.barcode_number || "—";
      const reusable = document.createElement("td"); reusable.append(boolPill(Boolean(item.reusable)));
      const whitelist = document.createElement("td"); whitelist.append(boolPill(Boolean(item.whitelisted)));
      const actions = document.createElement("td"); actions.className = "row-actions";
      const view = document.createElement("button"); view.className = "btn btn-sm btn-outline-primary"; view.type = "button"; view.textContent = "View"; view.addEventListener("click", () => viewItem(item));
      const edit = document.createElement("button"); edit.className = "btn btn-sm btn-outline-secondary"; edit.type = "button"; edit.textContent = "Edit"; edit.addEventListener("click", () => openItemModal(item));
      const remove = document.createElement("button"); remove.className = "btn btn-sm btn-outline-danger"; remove.type = "button"; remove.textContent = "Delete"; remove.addEventListener("click", () => deleteItem(item));
      actions.append(view, edit, remove); row.append(name, epc, barcode, reusable, whitelist, actions); body.append(row);
    }
    $("#items-caption").textContent = `Showing ${filtered.length} of ${itemRows.length} item${itemRows.length === 1 ? "" : "s"}.`;
    $("#items-total").textContent = itemRows.length;
    $("#items-whitelisted").textContent = itemRows.filter((item) => item.whitelisted).length;
    $("#items-reusable").textContent = itemRows.filter((item) => item.reusable).length;
    $("#items-nonreusable").textContent = itemRows.filter((item) => !item.reusable).length;
  }

  async function refreshItems() {
    const result = await api("/api/master/items");
    itemRows = Array.isArray(result.items) ? result.items : [];
    renderItems();
  }

  const itemModalElement = $("#item-modal");
  function viewItem(item) {
    const details = $("#item-view-details");
    details.replaceChildren();
    for (const [label, value] of Object.entries({
      "Item name": item.item_name, EPC: item.epc, "Barcode number": item.barcode_number || "—",
      Reusable: item.reusable ? "Yes" : "No", Whitelisted: item.whitelisted ? "Yes" : "No",
    })) {
      const row = document.createElement("div"); row.className = "detail-row";
      const key = document.createElement("span"); key.textContent = label;
      const val = document.createElement("strong"); val.textContent = value;
      row.append(key, val); details.append(row);
    }
    bootstrap.Modal.getOrCreateInstance($("#item-view-modal")).show();
  }

  function openItemModal(item = null) {
    const form = $("#item-form"); form.reset();
    $("#item-modal-title").textContent = "Edit item";
    $("#item-original-epc").value = item?.epc || "";
    $("#item-name").value = item?.item_name || "";
    $("#item-epc").value = item?.epc || "";
    $("#item-epc").readOnly = Boolean(item);
    $("#item-barcode").value = item?.barcode_number || "";
    $("#item-reusable").checked = Boolean(item?.reusable);
    $("#item-whitelisted").checked = Boolean(item?.whitelisted);
    bootstrap.Modal.getOrCreateInstance(itemModalElement).show();
  }

  async function deleteItem(item) {
    if (!window.confirm(`Delete ${item.item_name} (${item.epc}) from the active item list?`)) return;
    try {
      const result = await api("/api/master/items", { method: "DELETE", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ epcs: [item.epc] }) });
      toast(`Deleted ${result.deleted} item(s).`); await refreshItems();
    } catch (error) { toast(error.message, true); }
  }

  function setupItemsPage() {
    if (!$("#items-table-body")) return;
    refreshItems().catch((error) => toast(error.message, true));
    $("#items-search")?.addEventListener("input", renderItems);
    $("#item-search").addEventListener("input", renderItems);
    $("#filter-reusable").addEventListener("change", renderItems);
    $("#filter-whitelisted").addEventListener("change", renderItems);
    $("#items-refresh").addEventListener("click", () => refreshItems().catch((error) => toast(error.message, true)));
    $("#item-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const item = {
        item_name: $("#item-name").value.trim(), epc: $("#item-epc").value.trim(),
        barcode_number: $("#item-barcode").value.trim(),
        tag_status: itemRows.find((existing) => existing.epc === $("#item-original-epc").value)?.tag_status || "active",
        reusable: $("#item-reusable").checked, whitelisted: $("#item-whitelisted").checked,
      };
      try {
        const result = await api("/api/master/items", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(item) });
        bootstrap.Modal.getInstance(itemModalElement).hide();
        toast(result.updated ? "Item updated." : "Item added."); await refreshItems();
      } catch (error) { toast(error.message, true); }
    });
    $("#import-form").addEventListener("submit", async (event) => {
      event.preventDefault();
      const file = $("#item-file").files[0]; if (!file) return;
      const form = new FormData(); form.append("file", file);
      const feedback = $("#import-feedback"); feedback.textContent = "Importing file…";
      try {
        const result = await api("/api/master/items/import", { method: "POST", body: form });
        feedback.textContent = `${result.created} added, ${result.updated} updated, ${result.failed_count} invalid row(s).`;
        if (result.failed_rows?.length) feedback.textContent += ` ${result.failed_rows.slice(0, 5).map((row) => `Row ${row.row}: ${row.message}`).join("; ")}`;
        toast("Item file processed."); await refreshItems();
      } catch (error) { feedback.textContent = error.message; toast(error.message, true); }
    });
  }

  async function saveReaderSettings() {
    const result = await api("/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({
      reader_ip: $("#reader-ip").value,
      reader_username: $("#reader-username").value,
      reader_password: $("#reader-password").value,
      relay_on_duration: Number($("#relay-on-duration").value),
    }) });
    $("#reader-password").value = "";
    $("#middleware-ip").value = result.settings.middleware_ip || "";
    if ($("#reader-detail-callback")) $("#reader-detail-callback").textContent = result.settings.rfid_endpoint || "Unavailable";
    if (result.connected) toast(result.message);
    else showCredentialsWarning(result.message);
    await updateReaderChip();
  }

  function setupAntennaForm() {
    const form = $("#antenna-form");
    const ports = $$(".antenna-row", form).map(row => ({
      checkbox: $(".antenna-port", row),
      power: $(".antenna-power", row),
    }));
    const status = $("#antenna-status");
    const save = $("#antenna-save");
    function updateControls() {
      for (const { checkbox, power } of ports) power.disabled = !checkbox.checked;
      save.disabled = !ports.some(port => port.checkbox.checked);
    }
    form.addEventListener("change", updateControls);

    async function refresh() {
      form.inert = true;
      try {
        const result = await api("/api/reader/antennas");
        const active = result.antennas?.length ? result.antennas : [1, 2, 3, 4];
        const powers = [].concat(result.transmitPower ?? []);
        for (const { checkbox, power } of ports) {
          const index = active.indexOf(Number(checkbox.value));
          checkbox.checked = index >= 0;
          power.value = checkbox.checked ? (powers[powers.length === 1 ? 0 : index] ?? "") : "";
        }
        updateControls();
        status.textContent = "Loaded from the reader.";
      } catch (error) {
        status.textContent = error.message;
      } finally {
        form.inert = false;
      }
    }
    $("#antenna-refresh").addEventListener("click", refresh);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const selected = ports.filter(port => port.checkbox.checked);
      form.inert = true;
      try {
        const result = await api("/api/reader/antennas", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            antennas: selected.map(port => Number(port.checkbox.value)),
            transmitPower: selected.map(port => port.power.valueAsNumber),
          }),
        });
        status.textContent = result.message;
      } catch (error) {
        status.textContent = error.message;
      } finally {
        form.inert = false;
      }
    });
    refresh();
  }

  function setupReaderPage() {
    const form = $("#reader-settings-form");
    if (!form) return;
    setupAntennaForm();
    form.addEventListener("submit", (event) => { event.preventDefault(); saveReaderSettings().catch(handleConnectError); });
    const emptyItemsNotificationForm = $("#empty-items-notification-form");
    if (emptyItemsNotificationForm) {
      emptyItemsNotificationForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        try {
          const result = await api("/api/settings/empty-items-notification", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              interval: Number($("#empty-items-notify-interval").value),
              message: $("#empty-items-notify-message").value,
            }),
          });
          toast(result.message);
        } catch (error) { toast(error.message, true); }
      });
    }
    const reportFilterForm = $("#report-filter-form");
    if (reportFilterForm) {
      const durationInput = $("#report-filter-duration");
      const reportFilterStatus = $("#report-filter-status");
      const reportFilterSave = $("#report-filter-save");
      api("/api/reader/report-filter").then((result) => {
        if (result.duration !== null && result.duration !== undefined) durationInput.value = result.duration;
        else durationInput.placeholder = "Reader default";
        if (String(result.mode).toUpperCase() === "INVENTORY") {
          durationInput.disabled = true;
          reportFilterSave.disabled = true;
          reportFilterStatus.textContent = "Unavailable in INVENTORY mode. Configure Reporting Interval in the reader instead.";
        } else {
          reportFilterStatus.textContent = `Current reader mode: ${result.mode}. Applying changes briefly pauses and resumes inventory.`;
        }
      }).catch((error) => {
        reportFilterStatus.textContent = error.message;
      });
      reportFilterForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        reportFilterSave.disabled = true;
        try {
          const result = await api("/api/reader/report-filter", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ duration: Number(durationInput.value) }),
          });
          reportFilterStatus.textContent = `Applied to reader: ${result.duration} second(s).`;
          toast(result.message);
        } catch (error) {
          reportFilterStatus.textContent = error.message;
          toast(error.message, true);
        } finally {
          reportFilterSave.disabled = false;
        }
      });
    }
    $("#reader-ping").addEventListener("click", async () => {
      try {
        const result = await api("/api/reader/ping", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ reader_ip: $("#reader-ip").value }) });
        toast(result.message);
      } catch (error) { toast(error.message, true); }
    });
    $("#reader-connect").addEventListener("click", async () => {
      try { const result = await api("/api/reader/connect", { method: "POST" }); toast(result.message); await updateReaderChip(); }
      catch (error) { handleConnectError(error); }
    });
    $("#reader-disconnect").addEventListener("click", async () => {
      try { const result = await api("/api/reader/disconnect", { method: "POST" }); toast(result.message); await updateReaderChip(); }
      catch (error) { toast(error.message, true); }
    });
  }

  let eventRows = [];
  let clearBefore = 0;
  function renderRfidEvents() {
    const body = $("#rfid-events-body"); if (!body) return;
    const visible = eventRows.filter((event) => (event.timestamp || 0) > clearBefore);
    body.replaceChildren();
    if (!visible.length) {
      const row = document.createElement("tr"); row.innerHTML = '<td colspan="6" class="empty-cell">Waiting for tag detections…</td>'; body.append(row);
    }
    const consoleBody = $("#rfid-console"); consoleBody.replaceChildren();
    if (!visible.length) { const empty = document.createElement("div"); empty.className = "console-empty"; empty.textContent = "Waiting for the first RFID event."; consoleBody.append(empty); }
    for (const event of [...visible].reverse()) {
      const row = document.createElement("tr");
      const values = [formatDateTime(event), event.epc || "—", event.found ? event.item_name : "UNKNOWN ITEM"];
      for (const value of values) { const cell = document.createElement("td"); cell.textContent = value; if (value === event.epc) cell.className = "epc-text"; row.append(cell); }
      const reusable = document.createElement("td"); reusable.append(boolPill(event.reusable));
      const whitelist = document.createElement("td"); whitelist.append(boolPill(event.whitelisted));
      const decision = document.createElement("td"); decision.append(decisionBadge(event.decision)); row.append(reusable, whitelist, decision); body.append(row);
      const line = document.createElement("div"); line.className = "console-line";
      const time = document.createElement("span"); time.className = "console-time"; time.textContent = `[${event.time || "--:--:--"}]`;
      const detail = document.createElement("span"); detail.textContent = `EPC ${event.epc} | ${event.found ? event.item_name : "UNKNOWN ITEM"} | ${event.decision}`;
      detail.className = event.decision === "ALARM" ? "console-alarm" : "console-allowed"; line.append(time, detail); consoleBody.append(line);
    }
    consoleBody.scrollTop = consoleBody.scrollHeight;
  }

  async function refreshEvents() {
    const result = await api("/api/rfid/events?limit=300");
    eventRows = result.events || [];
    renderRfidEvents();
  }

  function setupRfidPage() {
    if (!$("#rfid-events-body")) return;
    $("#rfid-start").addEventListener("click", async () => {
      try { const result = await api("/api/rfid/start", { method: "POST" }); toast(result.message); await updateReaderChip(); }
      catch (error) { handleConnectError(error); }
    });
    $("#rfid-stop").addEventListener("click", async () => {
      try { const result = await api("/api/rfid/stop", { method: "POST" }); toast(result.message); await updateReaderChip(); }
      catch (error) { toast(error.message, true); }
    });
    $("#rfid-clear").addEventListener("click", async () => {
      try {
        const result = await api("/api/history", { method: "DELETE" });
        clearBefore = 0;
        eventRows = [];
        renderRfidEvents();
        toast(result.message);
      } catch (error) {
        toast(error.message, true);
      }
    });
    refreshEvents().catch((error) => toast(error.message, true));
    window.setInterval(() => refreshEvents().catch(() => {}), 1500);
  }

  let historyRows = [];
  function renderHistory() {
    const body = $("#history-body"); if (!body) return;
    const query = $("#history-search").value.trim().toLowerCase();
    const date = $("#history-date").value;
    const decision = $("#history-decision").value;
    const filtered = historyRows.filter((event) => {
      const textMatch = [event.epc, event.item_name].some((value) => String(value || "").toLowerCase().includes(query));
      const eventDate = event.timestamp ? new Date(event.timestamp * 1000).toISOString().slice(0, 10) : "";
      return textMatch && (!date || date === eventDate) && (!decision || decision === event.decision);
    });
    body.replaceChildren();
    if (!filtered.length) { const row = document.createElement("tr"); row.innerHTML = '<td colspan="7" class="empty-cell">No history records match these filters.</td>'; body.append(row); }
    for (const event of filtered) {
      const row = document.createElement("tr");
      for (const value of [formatDateTime(event), event.epc || "—", event.found ? event.item_name : "UNKNOWN ITEM"]) { const cell = document.createElement("td"); cell.textContent = value; row.append(cell); }
      const reusable = document.createElement("td"); reusable.append(boolPill(event.reusable));
      const whitelist = document.createElement("td"); whitelist.append(boolPill(event.whitelisted));
      const decisionCell = document.createElement("td"); decisionCell.append(decisionBadge(event.decision));
      const reason = document.createElement("td"); reason.textContent = event.reason || "—";
      row.append(reusable, whitelist, decisionCell, reason); body.append(row);
    }
    $("#history-caption").textContent = `${filtered.length} of ${historyRows.length} saved event(s).`;
  }

  async function refreshHistory() {
    const result = await api("/api/history?limit=5000"); historyRows = result.events || []; renderHistory();
  }

  function setupHistoryPage() {
    if (!$("#history-body")) return;
    refreshHistory().catch((error) => toast(error.message, true));
    $("#history-search").addEventListener("input", renderHistory);
    $("#history-date").addEventListener("change", renderHistory);
    $("#history-decision").addEventListener("change", renderHistory);
    $("#history-refresh").addEventListener("click", () => refreshHistory().catch((error) => toast(error.message, true)));
  }

  function setupReaderLossActions() {
    const pingButton = $("#reader-loss-ping");
    const reconnectButton = $("#reader-loss-reconnect");
    const feedback = $("#reader-loss-feedback");
    if (!pingButton || !reconnectButton || !feedback) return;
    const showFeedback = (message, isError = false) => {
      feedback.textContent = message;
      feedback.classList.remove("d-none", "is-error");
      if (isError) feedback.classList.add("is-error");
    };
    pingButton.addEventListener("click", async () => {
      pingButton.disabled = true;
      showFeedback("Checking network reachability…");
      try {
        const result = await api("/api/reader/ping", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({}),
        });
        showFeedback(result.message || "Reader is reachable.");
      } catch (error) {
        showFeedback(error.message || "Reader did not respond to the network check.", true);
      } finally {
        pingButton.disabled = false;
      }
    });
    reconnectButton.addEventListener("click", async () => {
      reconnectButton.disabled = true;
      showFeedback("Trying to log in to the reader…");
      try {
        const result = await api("/api/reader/connect", { method: "POST" });
        showFeedback(result.message || "Reader connected.");
        await updateReaderChip();
      } catch (error) {
        showFeedback(error.message || "Could not reconnect to the reader.", true);
        if (isCredentialsError(error.message)) showCredentialsWarning(error.message);
      } finally {
        reconnectButton.disabled = false;
      }
    });
  }


  updateClock(); window.setInterval(updateClock, 30000);
  updateReaderChip(); window.setInterval(updateReaderChip, 1000);
  updateInternetStatus(); window.setInterval(updateInternetStatus, 5000);
  if (page === "dashboard") { refreshDashboard().catch((error) => toast(error.message, true)); window.setInterval(() => refreshDashboard().catch(() => {}), 5000); }
  setupItemsPage(); setupReaderPage(); setupRfidPage(); setupHistoryPage(); setupReaderLossActions();
})();
