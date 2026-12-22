/* AskMe Workbench — result modal and version history module */
(() => {
  "use strict";
  const I18n = window.AskMeI18n;
  const t = (key, params, fallback) => I18n.t(key, params, fallback);

  window.AskMeResults = {
    attach(ctx) {
      const { S, $, api, toast, renderMathText } = ctx;

  // ------------------------------------------------------------ result modal
  const RESULT_SECTION_KEYS = [
    "task_restatement", "evidence_supported", "user_preferences", "user_constraints",
    "assumptions", "open_questions", "conflicts_and_conditions", "recommendations",
    "next_steps", "sources_and_versions",
  ];

  function resultStatusLabel(status) {
    return t("result.status." + String(status || "").toUpperCase(), null, status || "");
  }

  function sectionTitle(mode, key) {
    const m = mode === "coach" ? "coach" : "handoff";
    return t("result.section." + m + "." + key, null, key);
  }

  function openResult() {
    S.resultOpen = true;
    S.resultArtifactId = null;
    $("result-backdrop").hidden = false;
    refreshResultModal(false);
  }

  function closeResult() {
    S.resultOpen = false;
    $("result-backdrop").hidden = true;
  }

  function resultLabels() {
    const coach = !!(S.detail && S.detail.task && S.detail.task.task_mode === "coach");
    return coach
      ? { title: t("result.title.coach"), action: t("result.action.coach"), empty: t("result.empty.coach") }
      : { title: t("result.title.handoff"), action: t("result.action.handoff"), empty: t("result.empty.handoff") };
  }

  async function refreshResultModal(silent) {
    if (!S.taskId) return;
    try {
      const labels = resultLabels();
      if ($("result-title")) $("result-title").textContent = labels.title;
      const tid = encodeURIComponent(S.taskId);
      const [list, artsResp] = await Promise.all([
        api("GET", `/api/v1/panel/tasks/${tid}/result-requests`),
        api("GET", `/api/v1/panel/tasks/${tid}/result-artifacts`),
      ]);
      S.resultArtifacts = (artsResp && artsResp.artifacts) || [];
      const reqs = list.result_requests || [];
      let req = null;
      if (S.resultRequestId) req = reqs.find(x => x.result_request_id === S.resultRequestId) || reqs[0];
      else req = reqs[0] || null;
      if (!req) {
        S.resultRequestId = null;
        if (S.resultArtifacts.length) {
          S.resultDetail = { status: "READY", result_request_id: "", artifact: S.resultArtifacts[0] };
          renderResultDetail(S.resultDetail);
          return;
        }
        renderResultEmpty();
        return;
      }
      S.resultRequestId = req.result_request_id;
      const detail = await api("GET", `/api/v1/panel/result-requests/${encodeURIComponent(req.result_request_id)}`);
      S.resultDetail = detail;
      if (detail.artifact && !S.resultArtifacts.some(a => a.result_artifact_id === detail.artifact.result_artifact_id)) {
        S.resultArtifacts.unshift(detail.artifact);
      }
      if (S.resultArtifactId && !S.resultArtifacts.some(a => a.result_artifact_id === S.resultArtifactId)) {
        S.resultArtifactId = null;
      }
      renderResultDetail(detail);
    } catch (err) {
      if (!silent) $("result-body").textContent = err.message || t("result.error.load");
    }
  }

  function renderResultEmpty() {
    const body = $("result-body");
    body.replaceChildren();
    const card = document.createElement("div");
    card.className = "result-status-card";
    const labels = resultLabels();
    card.textContent = labels.empty;
    body.appendChild(card);
    $("btn-gen-result").textContent = labels.action;
    $("btn-gen-result").disabled = false;
    $("result-note").textContent = S.binding && S.binding.connected
      ? t("result.note.agentConnected")
      : t("result.note.agentDisconnected");
  }

  function renderResultHistory(arts, chosen, body) {
    const bar = document.createElement("div");
    bar.className = "result-history";
    const lab = document.createElement("label");
    lab.textContent = t("result.history.label");
    const sel = document.createElement("select");
    sel.id = "result-version-select";
    for (const a of arts) {
      const o = document.createElement("option");
      o.value = a.result_artifact_id;
      const when = I18n.formatDateTime(a.created_at || "");
      let status = "";
      if (a.status === "SUPERSEDED") status = t("result.status.SUPERSEDED");
      else if (a.status === "READY") status = t("result.status.CURRENT");
      o.textContent = status
        ? t("result.history.optionWithStatus", { version: a.version_no, when, status })
        : t("result.history.option", { version: a.version_no, when });
      if (chosen && a.result_artifact_id === chosen.result_artifact_id) o.selected = true;
      sel.appendChild(o);
    }
    sel.addEventListener("change", () => {
      S.resultArtifactId = sel.value;
      const picked = (S.resultArtifacts || []).find(a => a.result_artifact_id === sel.value);
      if (picked) {
        const base = S.resultDetail || { status: "READY", artifact: picked };
        renderResultDetail({ ...base, artifact: S.resultDetail && S.resultDetail.artifact ? S.resultDetail.artifact : base.artifact });
      }
    });
    const hint = document.createElement("span");
    hint.className = "muted small";
    hint.textContent = I18n.tn("result.history.total", arts.length);
    bar.append(lab, sel, hint);
    body.appendChild(bar);
  }

  function renderResultDoc(art, body) {
    const doc = document.createElement("div");
    doc.className = "result-doc";
    const cj = art.content_json || {};
    const coach = !!(S.detail && S.detail.task && S.detail.task.task_mode === "coach");
    const mode = coach ? "coach" : "handoff";
    for (const key of RESULT_SECTION_KEYS) {
      const h = document.createElement("h3");
      h.textContent = sectionTitle(mode, key);
      doc.appendChild(h);
      if (key === "task_restatement") {
        const p = document.createElement("p");
        renderMathText(p, cj[key] || "");
        doc.appendChild(p);
      } else {
        const rawItems = cj[key];
        const items = Array.isArray(rawItems) ? rawItems : (rawItems ? [String(rawItems)] : []);
        if (!items.length) {
          const p = document.createElement("p");
          p.className = "muted";
          p.textContent = t("result.emptySection");
          doc.appendChild(p);
        } else {
          const ul = document.createElement("ul");
          for (const item of items) {
            const li = document.createElement("li");
            renderMathText(li, item);
            ul.appendChild(li);
          }
          doc.appendChild(ul);
        }
      }
    }
    const links = document.createElement("div");
    links.className = "result-links";
    const lang = encodeURIComponent(I18n.lang);
    const md = document.createElement("a");
    md.href = `/api/v1/panel/result-artifacts/${encodeURIComponent(art.result_artifact_id)}/download?format=md&lang=${lang}`;
    md.textContent = t("result.download.markdown");
    const json = document.createElement("a");
    json.href = `/api/v1/panel/result-artifacts/${encodeURIComponent(art.result_artifact_id)}/download?format=json`;
    json.textContent = t("result.download.json");
    const lab = document.createElement("span");
    lab.className = "muted small";
    const statusLabel = art.status === "SUPERSEDED" ? t("result.status.SUPERSEDED") : t("result.status.CURRENT");
    lab.textContent = t("result.versionMeta", {
      version: art.version_no,
      snapshot: String(art.snapshot_id || "").slice(0, 12),
      status: statusLabel,
    });
    links.append(md, json, lab);
    body.appendChild(doc);
    body.appendChild(links);
  }

  function renderResultDetail(detail) {
    const body = $("result-body");
    body.replaceChildren();
    const status = detail.status;
    const card = document.createElement("div");
    card.className = "result-status-card";
    const rs = document.createElement("div");
    rs.className = "rs";
    rs.textContent = resultStatusLabel(status);
    const rm = document.createElement("div");
    rm.className = "rm";
    rm.textContent = detail.snapshot_id
      ? t("result.requestMetaWithSnapshot", {
          id: detail.result_request_id || "",
          snapshot: String(detail.snapshot_id).slice(0, 12),
        })
      : t("result.requestMeta", { id: detail.result_request_id || "" });
    card.append(rs, rm);
    if (detail.barriers && detail.barriers.length) {
      const b = document.createElement("div");
      b.className = "rm";
      const done = detail.barriers.filter(x => x.resolved_at).length;
      b.textContent = t("result.barriers", { done, total: detail.barriers.length });
      card.appendChild(b);
    }
    body.appendChild(card);

    const arts = S.resultArtifacts || [];
    const latestArt = detail.artifact || arts[0] || null;
    let chosen = null;
    if (S.resultArtifactId) chosen = arts.find(a => a.result_artifact_id === S.resultArtifactId) || null;
    if (!chosen) chosen = latestArt;
    if (arts.length) renderResultHistory(arts, chosen, body);

    if (chosen && latestArt && chosen.result_artifact_id !== latestArt.result_artifact_id) {
      const oldNote = document.createElement("div");
      oldNote.className = "result-status-card";
      oldNote.textContent = t("result.oldVersionNote", {
        version: chosen.version_no,
        latest: latestArt.version_no,
      });
      body.appendChild(oldNote);
    }

    if (chosen) {
      renderResultDoc(chosen, body);
    } else if (status === "WAITING_FOR_ANALYSIS") {
      const note = document.createElement("div");
      note.className = "result-status-card";
      note.textContent = t("result.waitingNote");
      body.appendChild(note);
    } else if (status === "QUEUED") {
      const note = document.createElement("div");
      note.className = "result-status-card";
      note.textContent = (S.binding && S.binding.connected)
        ? t("result.queuedNoteConnected")
        : t("result.queuedNoteDisconnected");
      body.appendChild(note);
    } else if (status === "STALE") {
      const note = document.createElement("div");
      note.className = "result-status-card";
      note.textContent = t("result.staleNote");
      body.appendChild(note);
    } else if (status === "FAILED" || status === "CANCELLED") {
      const note = document.createElement("div");
      note.className = "result-status-card";
      note.textContent = detail.error_message || t("result.failedNote");
      body.appendChild(note);
    } else {
      const note = document.createElement("div");
      note.className = "result-status-card";
      note.textContent = t("result.processingNote");
      body.appendChild(note);
    }

    const active = ["WAITING_FOR_ANALYSIS", "QUEUED", "CLAIMED", "GENERATING"].includes(status);
    $("btn-gen-result").disabled = active;
    const labels = resultLabels();
    $("btn-gen-result").textContent = (status === "READY" || status === "STALE")
      ? t("result.regenerate")
      : labels.action;
    if (chosen && latestArt && chosen.result_artifact_id !== latestArt.result_artifact_id) {
      $("result-note").textContent = t("result.note.oldVersion", { version: chosen.version_no });
    } else if (status === "READY") {
      $("result-note").textContent = t("result.note.ready");
    } else {
      $("result-note").textContent = active ? t("result.note.active") : t("result.note.idle");
    }
  }

  $("btn-result").addEventListener("click", openResult);
  $("btn-close-result").addEventListener("click", closeResult);
  $("result-backdrop").addEventListener("click", (e) => { if (e.target === $("result-backdrop")) closeResult(); });

  $("btn-gen-result").addEventListener("click", async () => {
    if (!S.taskId) return;
    try {
      const req = await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/result-requests`, {
        idempotency_key: newKey("panel-result"),
        expected_revision: S.detail.task.revision,
      });
      S.resultRequestId = req.result_request_id;
      S.resultArtifactId = null;
      toast(req.status === "WAITING_FOR_ANALYSIS" ? t("result.toast.waitingAnalysis") : t("result.toast.queued"));
      await refreshResultModal(false);
      await refreshBundle();
    } catch (err) {
      toast(I18n.translateError(err) || t("result.toast.failed"));
    }
  });


      return { openResult, closeResult, refreshResultModal };
    }
  };
})();