/* AskMe Workbench — learning strategies, learning plan and AI recommendation UI */
(() => {
  "use strict";
  const I18n = window.AskMeI18n;
  const t = (key, params, fallback) => I18n.t(key, params, fallback);

  window.AskMeLearningUI = {
    attach(ctx) {
      const { S, $, api, toast, openFocus, refreshBundle } = ctx;
      let learningModifierIds = [];
      let maxLearningModifiers = 3;
      let learningModifiersDraft = [];

  function strategyField(id, field, fallback) {
    const key = "learning.strategy." + id + "." + field;
    if (!I18n.has(key)) return fallback;
    if (field === "bestFor" || field === "loop") {
      return I18n.list(key, Array.isArray(fallback) ? fallback : []);
    }
    return I18n.t(key);
  }

  function strategyName(id, fallback) {
    return strategyField(id, "name", fallback || id || "");
  }

  function strategyTagline(doc) {
    if (!doc) return "";
    return strategyField(doc.id, "tagline", doc.tagline || "");
  }

  function localizedStrategyNameFromPayload(data) {
    const id = data && data.strategy_id;
    if (id && I18n.has("learning.strategy." + id + ".name")) return strategyName(id, data.strategy_name || id);
    return (data && (data.strategy_name || data.strategy_id)) || "";
  }

  // ------------------------------------------------------------- learning strategies
  async function loadLearningCatalog() {
    if (S.learningStrategies) return;
    try {
      const res = await api("GET", "/api/v1/panel/learning-strategies");
      S.learningStrategies = Array.isArray(res.strategies) ? res.strategies : [];
      S.defaultLearningStrategy = res.default_id || "adaptive";
      learningModifierIds = Array.isArray(res.modifier_ids) ? res.modifier_ids : [];
      maxLearningModifiers = Number(res.max_modifiers) || 3;
    } catch (_) {
      S.learningStrategies = [];
    }
  }

  function learningStrategyDoc(id) {
    const list = S.learningStrategies || [];
    return list.find(s => s.id === id) || list.find(s => s.id === S.defaultLearningStrategy) || list[0] || null;
  }

  function currentLearningStrategyId() {
    return (S.detail && S.detail.learning_strategy) || S.defaultLearningStrategy || "adaptive";
  }

  function currentLearningModifiers() {
    const list = (S.detail && S.detail.learning_strategy_modifiers) || [];
    return Array.isArray(list) ? list : [];
  }

  function renderLearningButton() {
    const btn = $("btn-learning");
    if (!btn) return;
    const id = currentLearningStrategyId();
    const doc = learningStrategyDoc(id);
    const mods = currentLearningModifiers();
    const name = doc ? strategyName(doc.id, doc.name) : strategyName(id, id);
    btn.textContent = t("topbar.learningMode", { name }) + (mods.length ? ` +${mods.length}` : "");
    const modNames = mods.map(mid => strategyName(mid, (learningStrategyDoc(mid) || {}).name || mid)).join(" + ");
    const tagline = doc ? strategyTagline(doc) : "";
    btn.title = tagline + (modNames ? t("learning.tooltip.enhancers", { names: modNames }) : "");
  }

  function renderLearningModifiers() {
    const box = $("learning-modifiers");
    const chips = $("learning-modifier-chips");
    if (!box || !chips) return;
    const available = learningModifierIds.filter(mid => mid !== S.learningDraftId && learningStrategyDoc(mid));
    if (!available.length) { box.hidden = true; chips.replaceChildren(); return; }
    box.hidden = false;
    $("learning-modifiers-max").textContent = String(maxLearningModifiers);
    chips.replaceChildren();
    for (const mid of available) {
      const doc = learningStrategyDoc(mid);
      const active = learningModifiersDraft.includes(mid);
      const chip = document.createElement("button");
      chip.type = "button"; chip.className = "modifier-chip" + (active ? " active" : "");
      const label = doc ? strategyName(doc.id, doc.name) : mid;
      chip.textContent = (active ? "✓ " : "+ ") + label;
      chip.title = doc ? strategyTagline(doc) : "";
      chip.addEventListener("click", () => {
        if (learningModifiersDraft.includes(mid)) {
          learningModifiersDraft = learningModifiersDraft.filter(x => x !== mid);
        } else {
          if (learningModifiersDraft.length >= maxLearningModifiers) {
            toast(t("learning.modifiers.max", { count: maxLearningModifiers }));
            return;
          }
          learningModifiersDraft = [...learningModifiersDraft, mid];
        }
        renderLearningModifiers();
      });
      chips.appendChild(chip);
    }
  }

  function populateNewTaskLearningSelect() {
    const sel = $("newtask-learning-strategy");
    if (!sel) return;
    const prev = sel.value || S.defaultLearningStrategy || "adaptive";
    sel.replaceChildren();
    const aiOpt = document.createElement("option");
    aiOpt.value = "__ai__";
    aiOpt.textContent = t("learning.newTask.aiOption");
    sel.appendChild(aiOpt);
    for (const s of (S.learningStrategies || [])) {
      const opt = document.createElement("option");
      opt.value = s.id;
      const name = strategyName(s.id, s.name);
      opt.textContent = s.is_default ? t("learning.option.default", { name }) : name;
      sel.appendChild(opt);
    }
    if (!sel.options.length) {
      const opt = document.createElement("option");
      opt.value = "adaptive"; opt.textContent = t("learning.option.adaptiveDefault"); sel.appendChild(opt);
    }
    sel.value = Array.from(sel.options).some(o => o.value === prev) ? prev : (S.defaultLearningStrategy || "adaptive");
  }

  function renderLearningDetail() {
    const box = $("learning-detail");
    const doc = learningStrategyDoc(S.learningDraftId);
    if (!box) return;
    if (!doc) { box.hidden = true; return; }
    box.hidden = false;
    $("learning-detail-name").textContent = strategyName(doc.id, doc.name);
    $("learning-detail-tagline").textContent = strategyTagline(doc);
    $("learning-detail-desc").textContent = strategyField(doc.id, "description", doc.description || "");
    const best = strategyField(doc.id, "bestFor", doc.best_for || []);
    $("learning-detail-best").textContent = (Array.isArray(best) ? best : []).join(" · ");
    const loopBox = $("learning-detail-loop");
    loopBox.replaceChildren();
    const steps = strategyField(doc.id, "loop", doc.loop || []);
    for (const step of (Array.isArray(steps) ? steps : [])) {
      const chip = document.createElement("span"); chip.textContent = step; loopBox.appendChild(chip);
    }
    // Agent instruction is intentionally shown as sent to the host Agent (canonical Chinese prompt).
    $("learning-detail-instruction").textContent = doc.instruction || "";
  }

  function renderLearningCards() {
    const box = $("learning-cards");
    if (!box) return;
    box.replaceChildren();
    for (const doc of (S.learningStrategies || [])) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "learning-card" + (doc.id === S.learningDraftId ? " active" : "");
      card.dataset.strategyId = doc.id;
      const title = document.createElement("b");
      const icon = document.createElement("span"); icon.className = "learning-icon";
      icon.textContent = strategyField(doc.id, "icon", doc.icon || "•");
      const name = document.createElement("span");
      const localizedName = strategyName(doc.id, doc.name);
      name.textContent = doc.is_default ? t("learning.option.default", { name: localizedName }) : localizedName;
      title.append(icon, name);
      const tagline = document.createElement("span"); tagline.textContent = strategyTagline(doc);
      card.append(title, tagline);
      card.addEventListener("click", () => {
        S.learningDraftId = doc.id;
        learningModifiersDraft = learningModifiersDraft.filter(mid => mid !== doc.id);
        renderLearningCards();
      });
      box.appendChild(card);
    }
    renderLearningModifiers();
    renderLearningDetail();
  }

  async function openLearningModal() {
    if (!S.taskId) return;
    await loadLearningCatalog();
    S.learningDraftId = currentLearningStrategyId();
    learningModifiersDraft = currentLearningModifiers().filter(mid => mid !== S.learningDraftId && learningModifierIds.includes(mid));
    renderStrategyRecommendation({ status: "NONE" });
    renderLearningCards();
    $("learning-backdrop").hidden = false;
  }

  function closeLearningModal() {
    const b = $("learning-backdrop"); if (b) b.hidden = true;
  }

  function renderStrategyRecommendation(data) {
    const box = $("learning-ai-result");
    if (!box) return;
    box.replaceChildren();
    box.className = "learning-ai-result";
    if (!data || data.status === "NONE") { box.hidden = true; return; }
    box.hidden = false;
    if (data.status === "PENDING") {
      box.classList.add("pending");
      box.textContent = t("learning.ai.pending");
      return;
    }
    if (data.status === "FAILED") {
      box.classList.add("failed");
      box.textContent = t("learning.ai.failed", { error: data.error || t("common.tryLater") });
      return;
    }
    box.classList.add("done");
    const name = localizedStrategyNameFromPayload(data);
    const doneText = data.applied
      ? t("learning.ai.applied", { name })
      : t("learning.ai.recommended", { name });
    box.textContent = doneText + (data.reason ? ` · ${data.reason}` : "");
  }

  async function pollStrategyRecommendation(taskId, remaining = 25) {
    if (S.taskId !== taskId) return;
    if (remaining <= 0) {
      renderStrategyRecommendation({ status: "FAILED", error: t("learning.ai.timeout") });
      return;
    }
    try {
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(taskId)}/recommend-strategy`);
      if (res.status === "PENDING") {
        renderStrategyRecommendation({ status: "PENDING" });
        window.setTimeout(() => pollStrategyRecommendation(taskId, remaining - 1), 1200);
        return;
      }
      if (res.status === "DONE") {
        renderStrategyRecommendation(res);
        if (res.applied && S.taskId === taskId) {
          if (S.detail) {
            S.detail.learning_strategy = res.strategy_id;
            if (Array.isArray(res.modifiers)) S.detail.learning_strategy_modifiers = res.modifiers;
          }
          S.learningDraftId = res.strategy_id;
          learningModifiersDraft = currentLearningModifiers().filter(mid => mid !== res.strategy_id && learningModifierIds.includes(mid));
          renderLearningButton();
          if (!$("learning-backdrop").hidden) renderLearningCards();
          toast(t("learning.toast.aiPicked", { name: localizedStrategyNameFromPayload(res) }));
          refreshBundle({ fit: false }).catch(() => {});
        }
        return;
      }
      if (res.status === "FAILED") {
        renderStrategyRecommendation(res);
        return;
      }
    } catch (_) { /* keep polling briefly */ }
    window.setTimeout(() => pollStrategyRecommendation(taskId, remaining - 1), 1200);
  }

  async function requestStrategyRecommendation(taskId, opts = {}) {
    const id = taskId || S.taskId;
    if (!id) return;
    const btn = $("btn-recommend-strategy");
    if (btn) btn.disabled = true;
    renderStrategyRecommendation({ status: "PENDING" });
    try {
      await api("POST", `/api/v1/panel/tasks/${encodeURIComponent(id)}/recommend-strategy`, { apply: true });
      pollStrategyRecommendation(id);
    } catch (err) {
      renderStrategyRecommendation({ status: "FAILED", error: I18n.translateError(err) });
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function learningSelectionDiffers(id, modifiers, currentId, currentModifiers) {
    if (id !== currentId) return true;
    const norm = (list) => Array.from(new Set((list || []).map(String))).sort().join("|");
    return norm(modifiers) !== norm(currentModifiers);
  }

  async function applyLearningStrategy() {
    if (!S.taskId || !S.learningDraftId) return;
    const id = S.learningDraftId;
    const modifiers = learningModifiersDraft.filter(mid => mid !== id);
    if (!learningSelectionDiffers(id, modifiers, currentLearningStrategyId(), currentLearningModifiers())) {
      closeLearningModal();
      return;
    }
    try {
      const res = await api("PUT", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/learning-strategy`, { strategy_id: id, modifiers });
      if (S.detail) {
        S.detail.learning_strategy = id;
        S.detail.learning_strategy_modifiers = (res && res.modifiers) || modifiers;
      }
      closeLearningModal();
      renderLearningButton();
      const doc = learningStrategyDoc(id);
      const name = doc ? strategyName(doc.id, doc.name) : strategyName(id, id);
      toast(modifiers.length
        ? t("learning.toast.switchedWithEnhancers", { name, count: modifiers.length })
        : t("learning.toast.switched", { name }));
      await refreshBundle({ fit: false });
    } catch (err) {
      toast(I18n.translateError(err) || t("learning.error.switchFailed"));
    }
  }

  $("btn-learning").addEventListener("click", openLearningModal);
  $("btn-close-learning").addEventListener("click", closeLearningModal);
  $("learning-backdrop").addEventListener("click", (e) => { if (e.target === $("learning-backdrop")) closeLearningModal(); });
  $("btn-apply-learning").addEventListener("click", applyLearningStrategy);
  $("btn-recommend-strategy").addEventListener("click", () => requestStrategyRecommendation(S.taskId));
  $("btn-retry-parent").addEventListener("click", () => {
    const pid = $("btn-retry-parent").dataset.parentId;
    if (pid) openFocus(pid);
  });

  // ------------------------------------------------------------- learning plan
  const VERDICT_KEYS = {
    MASTERED: "learning.verdict.MASTERED",
    PARTIAL: "learning.verdict.PARTIAL",
    NOT_YET: "learning.verdict.NOT_YET",
    UNKNOWN: "learning.verdict.UNKNOWN",
  };
  const PLAN_ACTION_KEYS = {
    answer: "learning.planAction.answer",
    retry: "learning.planAction.retry",
    review: "learning.planAction.review",
    continue: "learning.planAction.continue",
  };

  let planState = null;

  function closeLearningPlanModal() {
    const b = $("learning-plan-backdrop"); if (b) b.hidden = true;
  }

  function planChipText(chip) {
    if (chip && typeof chip === "object") {
      if (chip.key === "enhancer" && chip.params && chip.params.inner) {
        const strategy = strategyName(chip.params.strategy, chip.params.strategy);
        return "+" + strategy + ": " + planChipText(chip.params.inner);
      }
      const key = chip.key ? "learning.chip." + chip.key : "";
      if (key && I18n.has(key)) {
        const params = Object.assign({}, chip.params || {});
        if ("types" in params && !params.types) params.types = t("common.none");
        if ("tags" in params && !params.tags) params.tags = t("common.none");
        return I18n.t(key, params);
      }
      return chip.text || "";
    }
    return String(chip == null ? "" : chip);
  }

  function planRecommendationReason(rec) {
    if (!rec) return "";
    if (rec.reason_code) {
      const key = "learning.reason." + rec.reason_code;
      if (I18n.has(key)) return I18n.t(key, rec.reason_params || {});
    }
    return rec.reason || "";
  }

  function renderLearningPlanRows(items, plan, recId, tree) {
    if (plan.mode === "prerequisite_tree") {
      items.sort((a, b) => (b.depth || 0) - (a.depth || 0) || String(a.created_at || "").localeCompare(String(b.created_at || "")));
    }
    for (const it of items) {
      const row = document.createElement("div");
      row.className = "plan-item" + (it.question_id === recId ? " rec" : "");
      const branch = document.createElement("span"); branch.className = "plan-branch";
      branch.textContent = plan.mode === "prerequisite_tree" ? ("↳".repeat(Math.min(6, it.depth || 0)) || "●") : "•";
      const body = document.createElement("div"); body.className = "plan-body";
      const text = document.createElement("div"); text.className = "plan-text"; text.textContent = it.text || "";
      const metaParts = [];
      if (it.status) metaParts.push(t("question.status." + it.status, null, it.status));
      if (it.note) metaParts.push(it.note);
      if ((it.prerequisites || []).length) metaParts.push(I18n.tn("learning.plan.prereqCount", it.prerequisites.length));
      const meta = document.createElement("div"); meta.className = "plan-meta"; meta.textContent = metaParts.join(" · ");
      body.append(text, meta);
      const badge = document.createElement("span");
      let cls = "unanswered", vtext = t("learning.plan.unanswered");
      if (it.has_answer) {
        const v = it.verdict || "UNKNOWN";
        cls = v === "MASTERED" ? "mastered" : v === "PARTIAL" ? "partial" : (v === "NOT_YET" ? "notyet" : "unanswered");
        vtext = t(VERDICT_KEYS[v] || "learning.verdict.UNKNOWN", null, v);
      }
      badge.className = "plan-badge " + cls; badge.textContent = vtext;
      row.append(branch, body, badge);
      row.addEventListener("click", () => { closeLearningPlanModal(); openFocus(it.question_id); });
      tree.appendChild(row);
    }
  }

  function renderLearningPlanModal(res, append = false) {
    if (!append || !planState) planState = res;
    else {
      planState.plan.items = (planState.plan.items || []).concat((res.plan && res.plan.items) || []);
      planState.plan.offset = res.plan.offset;
      planState.plan.limit = res.plan.limit;
      planState.plan.has_more = res.plan.has_more;
      planState.plan.items_total = res.plan.items_total;
      planState.plan.items_capped = res.plan.items_capped;
    }
    const active = planState;
    const plan = active.plan || {};
    const strategy = active.strategy || {};
    const tree = $("learning-plan-tree");
    const newItems = append ? ((res.plan && res.plan.items) || []) : (plan.items || []);
    if (!append) {
      $("learning-plan-title").textContent = t("learningPlan.titleWithStrategy", {
        name: strategyName(strategy.id, strategy.name || t("learning.title")),
      });
      const summary = $("learning-plan-summary");
      summary.replaceChildren();
      const chips = (plan.summary && (plan.summary.chip_specs || plan.summary.chips)) || [];
      for (const chip of chips) {
        const el = document.createElement("span"); el.textContent = planChipText(chip);
        summary.appendChild(el);
      }
      const recBox = $("learning-plan-rec");
      const rec = plan.recommendation;
      recBox.replaceChildren();
      if (rec && rec.question_id) {
        recBox.hidden = false;
        const actionKey = PLAN_ACTION_KEYS[rec.action];
        const actionLabel = actionKey ? t(actionKey) : (rec.action || t("learning.planAction.continue"));
        const label = document.createElement("b");
        label.textContent = t("learning.plan.recommendAction", { action: actionLabel });
        const text = document.createElement("span"); text.className = "plan-rec-text"; text.textContent = rec.text || "";
        const reason = document.createElement("span"); reason.className = "plan-rec-reason"; reason.textContent = planRecommendationReason(rec);
        const btn = document.createElement("button");
        btn.type = "button"; btn.className = "primary"; btn.textContent = t("learning.plan.openQuestion");
        btn.addEventListener("click", () => { closeLearningPlanModal(); openFocus(rec.question_id); });
        recBox.append(label, text, reason, btn);
      } else {
        recBox.hidden = true;
      }
      tree.replaceChildren();
    }
    const recId = plan.recommendation && plan.recommendation.question_id;
    renderLearningPlanRows(newItems.slice(), plan, recId, tree);
    if (!append && !(plan.items || []).length) {
      const empty = document.createElement("p"); empty.className = "muted small"; empty.textContent = t("learning.plan.empty");
      tree.appendChild(empty);
    }
    const moreBox = $("learning-plan-more");
    const count = $("learning-plan-count");
    const loaded = (plan.items || []).length;
    const total = plan.items_total != null ? plan.items_total : loaded;
    if (moreBox) moreBox.hidden = !plan.has_more && loaded === total;
    if (count) {
      count.textContent = plan.items_capped
        ? t("learning.plan.showingCapped", { loaded, total })
        : t("learning.plan.showing", { loaded, total });
    }
    $("learning-plan-backdrop").hidden = false;
  }

  async function openLearningPlanModal() {
    if (!S.taskId) return;
    try {
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/learning-plan?limit=100&offset=0`);
      renderLearningPlanModal(res, false);
    } catch (err) {
      toast(I18n.translateError(err) || t("learning.plan.loadFailed"));
    }
  }

  async function loadMoreLearningPlan() {
    if (!S.taskId || !planState || !planState.plan || !planState.plan.has_more) return;
    const btn = $("btn-load-more-plan");
    if (btn) btn.disabled = true;
    try {
      const limit = planState.plan.limit || 100;
      const offset = (planState.plan.offset || 0) + limit;
      const res = await api("GET", `/api/v1/panel/tasks/${encodeURIComponent(S.taskId)}/learning-plan?limit=${limit}&offset=${offset}`);
      renderLearningPlanModal(res, true);
    } catch (err) {
      toast(I18n.translateError(err) || t("learning.plan.loadMoreFailed"));
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  $("btn-load-more-plan").addEventListener("click", loadMoreLearningPlan);
  $("btn-learning-plan").addEventListener("click", openLearningPlanModal);
  $("btn-close-learning-plan").addEventListener("click", closeLearningPlanModal);
  $("learning-plan-backdrop").addEventListener("click", (e) => { if (e.target === $("learning-plan-backdrop")) closeLearningPlanModal(); });


      return { loadLearningCatalog, learningStrategyDoc, currentLearningStrategyId, renderLearningButton,
               populateNewTaskLearningSelect, openLearningModal, closeLearningModal, closeLearningPlanModal,
               applyLearningStrategy, openLearningPlanModal, requestStrategyRecommendation,
               learningSelectionDiffers };
    }
  };
})();