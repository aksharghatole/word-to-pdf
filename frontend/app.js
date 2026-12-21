(() => {
  "use strict";

  const dropZone = document.getElementById("drop-zone");
  const fileInput = document.getElementById("file-input");
  const statusEl = document.getElementById("status");

  const MAX_SIZE = 20 * 1024 * 1024; // 20 MB
  const ALLOWED = [".docx", ".doc", ".odt", ".rtf", ".txt"];

  let lastFile = null;
  let converting = false;
  let batchRunning = false;

  function setStatus(html, kind = "") {
    statusEl.hidden = false;
    statusEl.className = `status ${kind}`.trim();
    statusEl.innerHTML = html;
  }

  function clearStatus() {
    statusEl.hidden = true;
    statusEl.innerHTML = "";
    statusEl.className = "status";
  }

  function escapeHtml(s) {
    return s.replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }

  function extOf(name) {
    const i = name.lastIndexOf(".");
    return i >= 0 ? name.slice(i).toLowerCase() : "";
  }

  function pdfNameFor(name) {
    const i = name.lastIndexOf(".");
    const base = i >= 0 ? name.slice(0, i) : name;
    return `${base}.pdf`;
  }

  function reservePdfName(name, used) {
    const original = pdfNameFor(name);
    if (!used) return original;
    let candidate = original, suffix = 2;
    const key = value => value.normalize("NFC").toLowerCase();
    while (used.has(key(candidate))) candidate = `${original.slice(0, -4)} (${suffix++}).pdf`;
    used.add(key(candidate));
    return candidate;
  }

  function validate(file) {
    if (!file) return "No file selected.";
    if (!ALLOWED.includes(extOf(file.name))) {
      return `Unsupported file type. Allowed: ${ALLOWED.join(", ")}`;
    }
    if (file.size > MAX_SIZE) return "File too large (max 20 MB).";
    if (file.size === 0) return "File is empty.";
    return null;
  }

  function downloadBlob(blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function bindBatchCancel() {
    const cancel = document.getElementById("cancel-batch");
    if (cancel) cancel.addEventListener("click", () => {
      if (activeBatch) activeBatch.cancelRequested = true;
      cancel.disabled = true;
      cancel.textContent = "Stopping after current file…";
    });
  }

  function renderBusy(filename) {
    setStatus(
      `<span class="spinner" aria-hidden="true"></span>
       <span>${batchRunning ? `Converting ${activeBatch.current} of ${activeBatch.total}: ` : "Converting "}<strong>${escapeHtml(filename)}</strong>…</span>
       ${batchRunning ? '<div><button type="button" class="action" id="cancel-batch">Cancel remaining</button></div>' : ""}`,
      "busy"
    );
    if (batchRunning) bindBatchCancel();
  }

  function renderSuccess(filename, downloadName) {
    setStatus(
      `<div class="status-row">
         <svg class="status-icon success" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
           <path d="M20 6 9 17l-5-5"/>
         </svg>
         <div>
           <div class="status-title">Done — ${escapeHtml(downloadName)} downloaded.</div>
           <div class="status-sub">Original: ${escapeHtml(filename)}</div>
         </div>
       </div>
       ${batchRunning ? "" : `<button type="button" class="action" id="convert-another">Convert another</button>`}`,
      "success"
    );
    const btn = document.getElementById("convert-another");
    if (btn && !batchRunning) {
      btn.addEventListener("click", () => {
        clearStatus();
        fileInput.click();
      });
    }
  }

  function renderError(message) {
    setStatus(
      `<div class="status-row">
         <svg class="status-icon error" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
           <circle cx="12" cy="12" r="10"/>
           <path d="M12 8v4M12 16h.01"/>
         </svg>
         <div>
           <div class="status-title">Conversion failed</div>
           <div class="status-sub">${escapeHtml(message)}</div>
         </div>
       </div>
       ${batchRunning ? "" : `<button type="button" class="action" id="retry">Try again</button>`}`,
      "error"
    );
    const btn = document.getElementById("retry");
    if (btn && !batchRunning) {
      btn.addEventListener("click", () => {
        if (lastFile) {
          uploadFile(lastFile);
        } else {
          clearStatus();
          fileInput.click();
        }
      });
    }
  }

  async function uploadFile(file, usedNames) {
    if (converting) return;
    const error = validate(file);
    if (error) {
      lastFile = null;
      renderError(error);
      return;
    }

    lastFile = file;

    const formData = new FormData();
    formData.append("file", file);

    converting = true;
    fileInput.disabled = true;
    dropZone.classList.add("busy");
    renderBusy(file.name);

    try {
      const res = await fetch("/api/convert", { method: "POST", body: formData });

      if (!res.ok) {
        let detail = `Server error (${res.status})`;
        try {
          const data = await res.json();
          if (typeof data?.detail === "string") detail = data.detail;
        } catch { /* non-JSON body */ }
        throw new Error(detail);
      }

      const blob = await res.blob();
      const tail = await blob.slice(Math.max(0, blob.size - 1024)).text();
      if (await blob.slice(0, 5).text() !== "%PDF-" || !/%%EOF[\x00\t\n\f\r ]*$/.test(tail)) {
        throw new Error("The server returned an invalid PDF. Please try again.");
      }
      const downloadName = reservePdfName(file.name, usedNames);
      downloadBlob(blob, downloadName);
      renderSuccess(file.name, downloadName);
      return true;
    } catch (err) {
      renderError(String(err?.message || "Conversion failed."));
    } finally {
      converting = false;
      fileInput.disabled = batchRunning;
      dropZone.classList.remove("busy");
      fileInput.value = "";
    }
  }

  function renderBatchProgress(index, total, filename) {
    setStatus(
      `<div>Converting ${index} of ${total}: <strong>${escapeHtml(filename)}</strong></div>
       <button type="button" class="action" id="cancel-batch">Cancel remaining</button>`,
      "busy"
    );
    bindBatchCancel();
  }

  function renderBatchSummary(total, succeeded, failed, cancelled) {
    const skipped = total - succeeded - failed.length;
    const details = failed.length
      ? `<div class="status-sub">Failed: ${failed.map(file => escapeHtml(file.name)).join(", ")}</div>`
      : "";
    const retry = failed.length
      ? '<button type="button" class="action" id="retry-failed">Retry failed files</button>'
      : "";
    const message = cancelled
      ? `Stopped after current file. ${skipped} remaining file(s) not attempted.`
      : `${succeeded} of ${total} documents converted.`;
    setStatus(`<div>${message}</div>${details}${retry}`, failed.length ? "error" : (cancelled ? "busy" : "success"));
    const retryButton = document.getElementById("retry-failed");
    if (retryButton) retryButton.addEventListener("click", () => uploadBatch(failed, true));
  }

  let activeBatch = null;

  async function uploadBatch(files, forceBatch = false) {
    if (converting || batchRunning) return;
    const batch = Array.from(files || []);
    if (!batch.length) return;
    if (batch.length > 10) { lastFile = null; renderError("Select at most 10 documents per batch."); return; }
    if (batch.length === 1 && !forceBatch) { await uploadFile(batch[0]); return; }

    batchRunning = true;
    activeBatch = { cancelRequested: false, current: 0, total: batch.length };
    fileInput.disabled = true;
    let succeeded = 0;
    const failed = [];
    const usedNames = new Set();
    let attempted = 0;
    try {
      for (const file of batch) {
        if (activeBatch.cancelRequested) break;
        attempted++;
        activeBatch.current = attempted;
        renderBatchProgress(attempted, batch.length, file.name);
        if (await uploadFile(file, usedNames)) succeeded++;
        else failed.push(file);
      }
    } finally {
      const cancelled = activeBatch.cancelRequested;
      activeBatch = null;
      batchRunning = false;
      fileInput.disabled = false;
      lastFile = null;
      renderBatchSummary(batch.length, succeeded, failed, cancelled);
    }
  }

  // Click to open file picker (ignore clicks that landed on inner buttons)
  dropZone.addEventListener("click", (e) => {
    if (converting || batchRunning || e.target.closest("button")) return;
    fileInput.click();
  });

  fileInput.addEventListener("change", (e) => {
    uploadBatch(e.target.files);
  });

  ["dragenter", "dragover"].forEach((evt) => {
    dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dropZone.classList.add("dragover");
    });
  });

  ["dragleave", "drop"].forEach((evt) => {
    dropZone.addEventListener(evt, (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (evt === "dragleave" && e.target !== dropZone) return;
      dropZone.classList.remove("dragover");
    });
  });

  dropZone.addEventListener("drop", (e) => {
    uploadBatch(e.dataTransfer?.files);
  });

  ["dragover", "drop"].forEach((evt) => {
    window.addEventListener(evt, (e) => {
      if (!dropZone.contains(e.target)) e.preventDefault();
    });
  });
})();