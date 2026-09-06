"use strict";

const byId = (id) => document.getElementById(id);
const statusLine = byId("status");
const clickCount = byId("click-count");
const textInput = byId("text-input");
const selectItem = byId("select-item");
const scrollList = byId("scroll-list");
const visibleRow = byId("visible-row");
const dragStage = byId("drag-stage");
const dragSource = byId("drag-source");
const dropZone = byId("drop-zone");
const dialog = byId("dialog");
const toggleOption = byId("toggle-option");
const doubleClickCount = byId("double-click-count");
const hotkeyZone = byId("hotkey-zone");
const pageToken = byId("page-token");

let eventSequence = 0;
let mouseDrag = false;

function renderState(state, syncControls = false) {
  clickCount.value = state.click_count;
  visibleRow.value = state.first_visible_row;
  doubleClickCount.value = state.double_click_count;
  statusLine.textContent = state.status;
  pageToken.textContent = state.page_token;
  dragSource.classList.toggle("dropped", state.dropped);
  dropZone.classList.toggle("complete", state.dropped);
  if (syncControls) {
    textInput.value = state.text_input;
    selectItem.value = state.selected_item;
    toggleOption.checked = state.toggle_on;
  }
}

async function postEvent(event) {
  eventSequence += 1;
  const response = await fetch("/event", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({...event, sequence: eventSequence}),
  });
  if (!response.ok) {
    statusLine.textContent = `Event error: ${response.status}`;
    return;
  }
  renderState(await response.json());
}

function addRows() {
  const fragment = document.createDocumentFragment();
  for (let row = 1; row <= 100; row += 1) {
    const item = document.createElement("div");
    item.className = "scroll-row";
    item.textContent = `Row ${String(row).padStart(3, "0")}`;
    item.dataset.row = row;
    fragment.appendChild(item);
  }
  scrollList.appendChild(fragment);
}

function sourcePosition() {
  return {
    x: Math.round(Number.parseFloat(dragSource.style.left) || 24),
    y: Math.round(Number.parseFloat(dragSource.style.top) || 64),
  };
}

function placeSourceAt(clientX, clientY) {
  const stageRect = dragStage.getBoundingClientRect();
  const sourceRect = dragSource.getBoundingClientRect();
  const left = Math.max(0, Math.min(clientX - stageRect.left - sourceRect.width / 2, stageRect.width - sourceRect.width));
  const top = Math.max(0, Math.min(clientY - stageRect.top - sourceRect.height / 2, stageRect.height - sourceRect.height));
  dragSource.style.left = `${Math.round(left)}px`;
  dragSource.style.top = `${Math.round(top)}px`;
}

function sourceOverlapsDropZone() {
  const sourceRect = dragSource.getBoundingClientRect();
  const zoneRect = dropZone.getBoundingClientRect();
  const centerX = sourceRect.left + sourceRect.width / 2;
  const centerY = sourceRect.top + sourceRect.height / 2;
  return centerX >= zoneRect.left && centerX <= zoneRect.right && centerY >= zoneRect.top && centerY <= zoneRect.bottom;
}

function completeDrop(clientX, clientY) {
  placeSourceAt(clientX, clientY);
  const position = sourcePosition();
  void postEvent({type: "drop", x: position.x, y: position.y});
}

byId("click-target").addEventListener("click", () => {
  void postEvent({type: "click"});
});

textInput.addEventListener("input", () => {
  void postEvent({type: "text_input", value: textInput.value});
});

selectItem.addEventListener("change", () => {
  void postEvent({type: "select_item", value: selectItem.value});
});

scrollList.addEventListener("scroll", () => {
  const rowHeight = scrollList.querySelector(".scroll-row").offsetHeight;
  const firstVisible = Math.min(100, Math.floor(scrollList.scrollTop / rowHeight) + 1);
  visibleRow.value = firstVisible;
  void postEvent({
    type: "scroll",
    scroll_top: Math.round(scrollList.scrollTop),
    first_visible_row: firstVisible,
  });
});

dragSource.addEventListener("dragstart", (event) => {
  mouseDrag = false;
  event.dataTransfer.setData("text/plain", "drag-source");
  event.dataTransfer.effectAllowed = "move";
});

dropZone.addEventListener("dragover", (event) => {
  event.preventDefault();
  event.dataTransfer.dropEffect = "move";
});

dropZone.addEventListener("drop", (event) => {
  event.preventDefault();
  completeDrop(event.clientX, event.clientY);
});

dragSource.addEventListener("mousedown", (event) => {
  if (event.button !== 0) return;
  mouseDrag = true;
});

document.addEventListener("mousemove", (event) => {
  if (!mouseDrag) return;
  placeSourceAt(event.clientX, event.clientY);
});

document.addEventListener("mouseup", (event) => {
  if (!mouseDrag || event.button !== 0) return;
  mouseDrag = false;
  placeSourceAt(event.clientX, event.clientY);
  if (sourceOverlapsDropZone()) {
    const position = sourcePosition();
    void postEvent({type: "drop", x: position.x, y: position.y});
  }
});

byId("open-dialog").addEventListener("click", () => {
  dialog.showModal();
  void postEvent({type: "dialog_open"});
});

byId("dialog-ok").addEventListener("click", () => {
  dialog.close("ok");
  void postEvent({type: "dialog_result", result: "ok"});
});

byId("dialog-cancel").addEventListener("click", () => {
  dialog.close("cancel");
  void postEvent({type: "dialog_result", result: "cancel"});
});

dialog.addEventListener("cancel", (event) => {
  event.preventDefault();
  dialog.close("cancel");
  void postEvent({type: "dialog_result", result: "cancel"});
});

toggleOption.addEventListener("change", () => {
  void postEvent({type: "toggle", checked: toggleOption.checked});
});

byId("double-click-target").addEventListener("dblclick", () => {
  void postEvent({type: "double_click"});
});

hotkeyZone.addEventListener("keydown", (event) => {
  if (["Control", "Shift", "Alt", "Meta"].includes(event.key)) return;
  const keys = [];
  if (event.ctrlKey) keys.push("Ctrl");
  if (event.altKey) keys.push("Alt");
  if (event.shiftKey) keys.push("Shift");
  if (event.metaKey) keys.push("Meta");
  keys.push(event.key.length === 1 ? event.key.toUpperCase() : event.key);
  const combo = keys.join("+");
  event.preventDefault();
  void postEvent({type: "hotkey", combo});
});

addRows();
fetch("/state", {cache: "no-store"})
  .then((response) => response.json())
  .then((state) => renderState(state, true))
  .catch(() => {
    statusLine.textContent = "State unavailable";
  });
