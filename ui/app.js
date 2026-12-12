const state = {
  authenticated: false,
  username: null,
  candidateName: '',
  keysMasked: {},
  filters: null,
  filterPresets: {},
  allSources: [],
  authMode: 'login',
  shortlist: [],
  tracker: [],
  attention: [],
  runs: [],
  local_runs: [],
  modelOptions: [],
  selectedModel: localStorage.getItem('applybot_model') || 'auto',
  profileIsSample: true,
  stageFilter: 'ALL',
  bandFilter: 'ALL',
  sortBy: 'reply',
  search: '',
  selectedId: null,
  detailCache: {},
  busyIds: new Set(),
  packetBusyIds: new Set(),
  buildingIdeaIndex: {},
  pptSlideIdx: 0,
  pptPacket: null,
};

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(str) {
  return String(str ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function toast(msg, isError = false) {
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('error', isError);
  el.classList.remove('hidden');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => el.classList.add('hidden'), 4200);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function renderTopControls(data) {
  const pill = $('#provider-pill');
  if (data.nvidia_configured) {
    pill.textContent = 'NVIDIA NIM Active';
    pill.classList.remove('warn');
  } else if (data.groq_configured) {
    pill.textContent = 'Groq Only (Add NVIDIA_API_KEY)';
    pill.classList.add('warn');
  } else {
    pill.textContent = 'No LLM Key';
    pill.classList.add('warn');
  }

  state.profileIsSample = !!data.profile_is_sample;
  if (data.candidate_name) state.candidateName = data.candidate_name;
  $('#btn-profile').textContent = state.profileIsSample ? 'Resume (Upload .tex)' : 'Resume ✓';
  if (data.username) {
    $('#user-badge').textContent = `@${data.username}`;
    $('#user-badge').classList.remove('hidden');
    $('#btn-logout').classList.remove('hidden');
  }
  if (data.keys_masked) state.keysMasked = data.keys_masked;
  if (data.filters) state.filters = data.filters;
  if (data.filter_presets) state.filterPresets = data.filter_presets;
  if (data.all_sources) state.allSources = data.all_sources;

  const sel = $('#model-select');
  const opts = data.model_options || [];
  if (!opts.length) return;
  sel.innerHTML = opts.map((m) => `<option value="${esc(m.id)}">${esc(m.label)}</option>`).join('');
  if (opts.some((m) => m.id === state.selectedModel)) {
    sel.value = state.selectedModel;
  } else {
    state.selectedModel = opts[0].id;
    sel.value = state.selectedModel;
  }
}

function updateCounts() {
  const counts = { ALL: state.shortlist.length, Inbox: 0, Shortlisted: 0, Finalized: 0, Skipped: 0 };
  for (const j of state.shortlist) {
    counts[j.stage] = (counts[j.stage] || 0) + 1;
  }
  for (const [k, v] of Object.entries(counts)) {
    const el = $(`#cnt-${k}`);
    if (el) el.textContent = v;
  }
  $('#tab-count-pipeline').textContent = state.shortlist.length;
  $('#tab-count-tracker').textContent = state.tracker.length;
  $('#tab-count-ops').textContent = state.attention.filter((a) => !a.done).length;
}

function filteredJobs() {
  const q = state.search.trim().toLowerCase();
  const list = state.shortlist.filter((j) => {
    if (state.stageFilter !== 'ALL' && j.stage !== state.stageFilter) return false;
    if (state.bandFilter !== 'ALL' && j.band !== state.bandFilter) return false;
    if (q) {
      const hay = `${j.company} ${j.role} ${j.location} ${j.source}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
  list.sort((a, b) => {
    if (state.sortBy === 'fit') return (b.fit || 0) - (a.fit || 0);
    if (state.sortBy === 'added') return (b.added || '').localeCompare(a.added || '');
    return (b.reply_chance || 0) - (a.reply_chance || 0);
  });
  return list;
}

function renderJobList() {
  const container = $('#job-list');
  const jobs = filteredJobs();
  if (!jobs.length) {
    container.innerHTML = state.shortlist.length
      ? `<div class="empty-state">No jobs match the current filter.</div>`
      : `<div class="empty-state">No jobs saved in this session yet.<div style="margin-top:10px;"><button id="btn-empty-sweep" class="btn btn-primary btn-sm">Fetch Curated Jobs Now</button></div></div>`;
    const btnEmpty = $('#btn-empty-sweep');
    if (btnEmpty) btnEmpty.addEventListener('click', () => triggerRun('sweep'));
    return;
  }
  container.innerHTML = jobs
    .map((j) => {
      const selected = j.id === state.selectedId ? 'selected' : '';
      return `
      <div class="job-card ${selected}" data-id="${esc(j.id)}">
        <div class="job-card-top">
          <div>
            <div class="job-company">${esc(j.company)}</div>
            <div class="job-role">${esc(j.role)}</div>
          </div>
          <span class="score-chip band-${esc(j.band)}">${esc(j.reply_chance)} · ${esc(j.band)}</span>
        </div>
        <div class="job-meta">
          <span class="stage-badge stage-${esc(j.stage)}">${esc(j.stage)}</span>
          <span>Fit ${esc(j.fit)}%</span>
          ${j.location ? `<span>· ${esc(j.location)}</span>` : ''}
          ${j.has_ideas ? `<span>· 5 ideas</span>` : ''}
          ${j.has_packet ? `<span>· 10-slide PPTX</span>` : ''}
        </div>
      </div>`;
    })
    .join('');

  $$('.job-card').forEach((card) => {
    card.addEventListener('click', () => selectJob(card.dataset.id));
  });
}

function renderStep1Section(detail) {
  const doc = detail.ideas_doc;
  const isBusy = state.busyIds.has(detail.id);
  const isBuilding = state.packetBusyIds.has(detail.id);
  const buildingIdx = state.buildingIdeaIndex[detail.id];
  const siteVal = detail.website || (doc && doc.website) || '';

  if (isBusy) {
    return `
      <div class="ideas-panel">
        <div class="ideas-header">
          <h3>Step 1: Deep Company Research &amp; 5 Ranked Ideas</h3>
          <span class="muted">Running 12+ web searches/fetches &amp; synthesizing...</span>
        </div>
        <div class="empty-state">Researching website, pricing, docs, competitors, reviews, and JD signals...</div>
      </div>`;
  }

  if (!doc || !doc.ideas || !doc.ideas.length) {
    return `
      <div class="ideas-panel">
        <div class="ideas-header">
          <div>
            <h3>Step 1: Deep Company Research &amp; 5 Ranked Ideas</h3>
            <div class="muted">Shortlist this role or run Step 1 to research the company (12+ public sources) and rank 5 evidence-backed ideas.</div>
          </div>
        </div>
        <div class="stop-gate-row">
          <input id="input-website" type="url" placeholder="Optional company website (e.g. https://company.com)" value="${esc(siteVal)}" />
          <button class="btn btn-primary btn-sm" id="btn-gen-ideas">Run Step 1: Research &amp; 5 Ideas</button>
        </div>
      </div>`;
  }

  const brief = doc.research_brief || {};
  const briefHtml = brief.what_they_do
    ? `
      <div class="brief-grid">
        <div class="brief-box">
          <div class="lbl">What They Do</div>
          <div>${esc(brief.what_they_do)}</div>
          ${(brief.products_and_services || []).length
            ? `<div style="margin-top:6px;"><strong>Products:</strong> ${esc(brief.products_and_services.join(' · '))}</div>` : ''}
        </div>
        <div class="brief-box">
          <div class="lbl">Where They're Heading</div>
          <div>${esc(brief.where_heading)}</div>
          ${brief.simple_analogy ? `<div style="margin-top:6px;"><strong>Analogy:</strong> ${esc(brief.simple_analogy)}</div>` : ''}
        </div>
        <div class="brief-box">
          <div class="lbl">JD Insights</div>
          <div>${esc(brief.jd_insights)}</div>
          ${brief.evidence_gaps ? `<div class="muted" style="margin-top:6px;"><strong>Gaps:</strong> ${esc(brief.evidence_gaps)}</div>` : ''}
        </div>
      </div>
      ${(brief.key_sources || []).length ? `
        <div class="news-list" style="margin-bottom:12px;">
          ${brief.key_sources.map((src) => `<a href="${esc(src.url)}" target="_blank" rel="noreferrer">${esc(src.label || src.url)} (${esc(src.date || 'accessed')}) ↗</a>`).join('')}
        </div>` : ''}`
    : '';

  const cardsHtml = doc.ideas
    .map((idea) => {
      const picked = doc.selected_index === idea.index;
      const buildingThis = isBuilding && buildingIdx === idea.index;
      const fname = idea.feature_name || idea.title;
      const prob = idea.problem_noticed || idea.problem_observed;
      const sol = idea.proposed_solution || idea.pitch;
      const jdRel = idea.jd_relevance || idea.proof_match;
      const strength = idea.pitch_strength || idea.score;
      return `
      <div class="idea-card ${picked ? 'picked' : ''}">
        <div class="idea-top">
          <div class="idea-title">#${idea.index}. ${esc(fname)}</div>
          <div class="idea-tags">
            <span class="idea-type">${esc(idea.type)}</span>
            <span class="idea-meta-pill">${esc(idea.effort)}</span>
            <span class="idea-meta-pill">${esc(strength)}/10</span>
          </div>
        </div>
        <div class="idea-row"><strong>Problem noticed:</strong> ${esc(prob)}</div>
        ${idea.evidence ? `<div class="idea-row"><strong>Evidence:</strong> ${esc(idea.evidence)}</div>` : ''}
        <div class="idea-row"><strong>Proposed solution:</strong> ${esc(sol)}</div>
        ${idea.business_impact ? `<div class="idea-row"><strong>Business impact:</strong> ${esc(idea.business_impact)}</div>` : ''}
        ${jdRel ? `<div class="idea-row"><strong>JD relevance:</strong> ${esc(jdRel)}</div>` : ''}
        <div class="idea-foot">
          <span class="muted">
            ${buildingThis
              ? `Picked Idea #${idea.index} — building 10-slide PPTX now...`
              : picked ? 'Picked for Step 2 ✓' : 'Select this idea or jump straight to Step 2'}
          </span>
          <div style="display:flex; gap:6px;">
            <button class="btn btn-sm btn-ghost btn-pick-idea" data-idx="${idea.index}" ${isBuilding ? 'disabled' : ''}>
              ${picked ? 'Picked ✓' : 'Pick Only'}
            </button>
            <button class="btn btn-sm btn-primary btn-pick-build" data-idx="${idea.index}" ${isBuilding ? 'disabled' : ''}>
              ${buildingThis ? 'Building 10-Slide PPTX...' : 'Pick & Build 10-Slide PPTX'}
            </button>
          </div>
        </div>
      </div>`;
    })
    .join('');

  const pickedIdeaObj = doc.ideas.find((i) => i.index === buildingIdx);
  const buildingBanner = isBuilding
    ? `<div class="building-banner">Picked Idea #${esc(buildingIdx || 1)}${pickedIdeaObj ? ` (${esc(pickedIdeaObj.feature_name || pickedIdeaObj.title)})` : ''} — generating 10-slide PPTX from your master template...</div>`
    : '';

  return `
    <div class="ideas-panel">
      <div class="ideas-header">
        <div>
          <h3>Step 1: Deep Company Research &amp; 5 Ranked Ideas</h3>
          <div class="muted">${esc(doc.searches_and_fetches || 12)} searches/fetches · <code>${esc(doc.model || 'llm')}</code></div>
        </div>
        <div style="display:flex; gap:6px; align-items:center;">
          <input id="input-website" type="url" placeholder="Company website" value="${esc(siteVal)}" style="padding:5px 8px; border:1px solid var(--border-strong); border-radius:6px; font-size:12px;" />
          <button class="btn btn-ghost btn-sm" id="btn-regen-ideas" ${isBuilding ? 'disabled' : ''}>Re-run Step 1</button>
        </div>
      </div>
      ${briefHtml}
      ${doc.recommendation ? `<div class="callout" style="margin-bottom:12px;"><strong>Recommendation:</strong> ${esc(doc.recommendation)}</div>` : ''}
      <div class="ideas-grid">${cardsHtml}</div>
      ${buildingBanner}
      <div class="stop-gate">
        <div style="font-weight:600; font-size:13px;">${esc(doc.stop_prompt || "Reply with your pick, your own idea, or changes. Or just say go and I'll build the PPT on idea #1.")}</div>
        <div class="stop-gate-row">
          <input id="input-custom-idea" type="text" placeholder="Optional: add your own idea or tweaks before running Step 2..." ${isBuilding ? 'disabled' : ''} />
          <button class="btn btn-primary btn-sm" id="btn-go-build" ${isBuilding ? 'disabled' : ''}>${isBuilding && buildingIdx === 1 ? 'Building #1 PPTX...' : 'Go (Build 10-Slide PPTX on #1)'}</button>
          <button class="btn btn-sm" id="btn-custom-build" ${isBuilding ? 'disabled' : ''}>Build with Custom Note</button>
        </div>
      </div>
    </div>`;
}

function renderStep2Section(detail) {
  const busy = state.packetBusyIds.has(detail.id);
  const pkt = detail.packet;
  const buildingIdx = state.buildingIdeaIndex[detail.id];
  if (busy) {
    return `
      <div class="packet-panel" id="step2-panel">
        <div class="ideas-header">
          <h3>Step 2: 10-Slide Template Deck &amp; Outreach</h3>
          <span class="muted">${buildingIdx ? `Building for Idea #${buildingIdx}...` : 'Populating Recruiter_Product_Pitch_Master_Template.pptx...'}</span>
        </div>
        <div class="empty-state">Filling all 10 slides, company-specific speaker notes, 3-line summary, and Founder/HR outreach...</div>
      </div>`;
  }
  if (!pkt) {
    return `
      <div class="packet-panel" id="step2-panel">
        <div class="ideas-header">
          <div>
            <h3>Step 2: 10-Slide Template Deck &amp; Outreach</h3>
            <div class="muted">Waiting on your Step 1 pick (or click Build 10-Slide PPTX to run Step 2 using your selected idea).</div>
          </div>
          <button class="btn btn-primary btn-sm" id="btn-build-packet">Build 10-Slide PPTX</button>
        </div>
      </div>`;
  }

  const urls = pkt.download_urls || {};
  const qa = pkt.qa || {};
  const slides = pkt.slides_preview || [];

  return `
    <div class="packet-panel" id="step2-panel">
      <div class="ideas-header">
        <div>
          <h3>Step 2: 10-Slide Template Deck — ${esc(pkt.feature_name || '')}</h3>
          <div class="muted">Template: <code>${esc(pkt.template_used || 'Recruiter_Product_Pitch_Master_Template.pptx')}</code> · Model: <code>${esc(pkt.model || '')}</code> · ${esc(qa.slide_count || 10)} slides</div>
        </div>
        <div style="display:flex; gap:6px; flex-wrap:wrap;">
          <button class="btn btn-primary btn-sm" id="btn-preview-ppt">Preview PPT Slides</button>
          ${(urls['deck.pptx'] || pkt.pptx_base64) ? `<a class="btn btn-sm" id="btn-download-pptx" href="${esc(_packetDownloadHref(pkt))}" download="deck.pptx">Download PPTX ↓</a>` : ''}
          ${urls['outreach.md'] ? `<a class="btn btn-sm" href="${esc(urls['outreach.md'])}" target="_blank">Outreach.md ↗</a>` : ''}
          <button class="btn btn-ghost btn-sm" id="btn-build-packet">Rebuild PPTX</button>
        </div>
      </div>

      ${pkt.is_sample_profile ? `<div class="callout" style="margin-bottom:10px;">Note: Slide 10 uses placeholders because your real resume isn't uploaded yet. Click <strong>Resume (Upload .tex)</strong> in the top bar to upload your LaTeX resume.</div>` : ''}

      ${pkt.review && pkt.review.status === 'completed' ? `
        <div class="review-box ${pkt.review.verdict === 'REFINED' ? 'refined' : ''}">
          <div style="display:flex; justify-content:space-between; flex-wrap:wrap; gap:6px; margin-bottom:4px;">
            <strong>Second-Model Review: ${esc(pkt.review.verdict)} (Clarity ${esc(pkt.review.clarity_score)}/10 · Conciseness ${esc(pkt.review.conciseness_score)}/10)</strong>
            <span class="muted">Reviewer: <code>${esc(pkt.review.reviewer_model)}</code></span>
          </div>
          ${pkt.review.review_notes ? `<div>${esc(pkt.review.review_notes)}</div>` : ''}
          ${(pkt.review.changes_made || []).length ? `<ul class="reasons-list" style="margin-top:6px;">${pkt.review.changes_made.map((c) => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}
        </div>` : ''}

      ${(pkt.summary_lines || []).length ? `
        <div class="brief-box" style="margin-bottom:10px;">
          <div class="lbl">3-Line Deck Summary</div>
          <ul class="reasons-list">${pkt.summary_lines.map((l) => `<li>${esc(l)}</li>`).join('')}</ul>
        </div>` : ''}

      <div class="outreach-grid">
        <div class="msg-card">
          <div class="msg-head">
            <strong>Founder Outreach (${esc(qa.founder_words || 0)}/80 words)</strong>
            <button class="btn btn-ghost btn-sm btn-copy" data-copy="${esc(pkt.founder_outreach || '')}">Copy</button>
          </div>
          <div>${esc(pkt.founder_outreach || '')}</div>
        </div>
        <div class="msg-card">
          <div class="msg-head">
            <strong>HR / Recruiter Outreach (${esc(qa.hr_words || 0)}/80 words)</strong>
            <button class="btn btn-ghost btn-sm btn-copy" data-copy="${esc(pkt.hr_outreach || '')}">Copy</button>
          </div>
          <div>${esc(pkt.hr_outreach || '')}</div>
        </div>
      </div>

      ${slides.length ? `
        <details style="margin-top:12px;">
          <summary style="cursor:pointer; font-weight:700; font-size:12.5px; color:var(--muted);">10-Slide Outline &amp; Speaker Notes (${slides.length} slides)</summary>
          <div class="slides-preview">
            ${slides.map((sl) => `
              <div class="slide-mini">
                <div class="slide-mini-num">SLIDE ${String(sl.number).padStart(2, '0')} / 10</div>
                <div class="slide-mini-title">${esc(sl.title)}</div>
                <div class="muted">${esc((sl.fields || []).slice(2, 6).join(' · '))}</div>
                ${sl.notes ? `<div class="slide-mini-notes"><strong>Notes:</strong> ${esc(sl.notes.slice(0, 160))}${sl.notes.length > 160 ? '...' : ''}</div>` : ''}
              </div>`).join('')}
          </div>
        </details>` : ''}
    </div>`;
}

// ---------------------------------------------------------------- Interactive 16:9 PPT Slide Previewer

function buildSlideHtml(pkt, num) {
  const spec = pkt.deck_spec || {};
  const sd = spec[`slide_${String(num).padStart(2, '0')}`];
  const feature = pkt.feature_name || spec.feature_name || 'Feature Concept';
  const company = pkt.company || spec.company || 'Company';
  const role = pkt.role || spec.exact_role || 'Product Manager';
  const monthYear = spec.month_year || '';
  const foot = `${esc(feature.toUpperCase())} / INDEPENDENT PRODUCT CONCEPT`;
  const pg = `${String(num).padStart(2, '0')} / 10`;

  // Fallback generic card if deck_spec.json isn't present
  if (!sd) {
    const prev = (pkt.slides_preview || [])[num - 1] || { title: `Slide ${num}`, fields: [] };
    return {
      dark: num === 1 || num === 10,
      notes: prev.notes || '',
      html: `
        <div><div class="ppt-kicker">SLIDE ${pg}</div><div class="ppt-h1">${esc(prev.title)}</div></div>
        <div class="ppt-body"><div class="ppt-card"><div class="ppt-card-txt">${esc((prev.fields || []).join(' · '))}</div></div></div>
        <div class="ppt-foot"><span>${foot}</span><span>${pg}</span></div>`,
    };
  }

  let bodyHtml = '';
  let kicker = '';
  let title = sd.title || '';

  if (num === 1) {
    kicker = `${esc(company.toUpperCase())} / ${esc(role.toUpperCase())}`;
    bodyHtml = `
      <div class="ppt-cols ppt-cols-2" style="align-items:center;">
        <div>
          <div style="font-size:20px; font-weight:700; color:#5eead4; margin-bottom:8px;">${esc(feature)}</div>
          <div style="font-size:15px; opacity:0.9; margin-bottom:18px;">${esc(sd.promise)}</div>
          <div style="font-size:13px; font-weight:700;">${esc(pkt.candidate_name || state.candidateName || state.username || 'Candidate')}</div>
          <div style="font-size:12px; opacity:0.75;">${esc(role)} · ${esc(monthYear)}</div>
        </div>
        <div class="ppt-card" style="display:flex; flex-direction:column; gap:8px;">
          <div class="ppt-card-lbl">ILLUSTRATIVE CONCEPT</div>
          <div class="ppt-card"><div class="ppt-card-lbl">01</div><div class="ppt-card-txt">${esc(sd.step_1)}</div></div>
          <div class="ppt-card"><div class="ppt-card-lbl">02</div><div class="ppt-card-txt">${esc(sd.step_2)}</div></div>
          <div class="ppt-card"><div class="ppt-card-lbl">03</div><div class="ppt-card-txt">${esc(sd.step_3)}</div></div>
        </div>
      </div>`;
  } else if (num === 2) {
    kicker = '02 / PRODUCT OBSERVATION';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-2">
        <div class="ppt-card">
          <div class="ppt-card-lbl">${esc(sd.surface_label)}</div>
          <div class="ppt-card-txt" style="margin:10px 0;">${esc(sd.reconstruction)}</div>
          <div class="ppt-card-sub" style="color:#0f766e; font-weight:700;">${esc(sd.highlight_step)}</div>
        </div>
        <div style="display:flex; flex-direction:column; gap:10px;">
          <div class="ppt-card"><div class="ppt-card-lbl">EXISTING CAPABILITY</div><div class="ppt-card-txt">${esc(sd.existing_capability)}</div></div>
          <div class="ppt-card"><div class="ppt-card-lbl">THE MOMENT TO EXPLORE</div><div class="ppt-card-txt">${esc(sd.moment_to_explore)}</div></div>
        </div>
      </div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.source_footer)}</div>`;
  } else if (num === 3) {
    kicker = '03 / EVIDENCE & OPPORTUNITY';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-3">
        ${[1, 2, 3].map((i) => `
          <div class="ppt-card">
            <div class="ppt-card-lbl">EVIDENCE ${i} / ${esc(sd[`e${i}_type`])}</div>
            <div class="ppt-card-txt">${esc(sd[`e${i}_finding`])}</div>
            <div class="ppt-card-sub">${esc(sd[`e${i}_source`])}</div>
          </div>`).join('')}
      </div>
      <div class="ppt-bar-dark">${esc(sd.open_question)}</div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.limitations)}</div>`;
  } else if (num === 4) {
    kicker = '04 / BUSINESS CASE';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-4">
        <div class="ppt-card"><div class="ppt-card-lbl">USER MOMENT</div><div class="ppt-card-txt">${esc(sd.user_moment)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">NEW BEHAVIOR</div><div class="ppt-card-txt">${esc(sd.new_behavior)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">PRODUCT METRIC</div><div class="ppt-card-txt">${esc(sd.product_metric)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">BUSINESS VALUE</div><div class="ppt-card-txt">${esc(sd.business_value)}</div></div>
      </div>
      <div class="ppt-bar-dark">${esc(sd.hypothesis)}</div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.source_footer)}</div>`;
  } else if (num === 5) {
    kicker = '05 / PROPOSED SOLUTION';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-3">
        <div class="ppt-card"><div class="ppt-card-lbl">01 TRIGGER / INPUT</div><div class="ppt-card-txt">${esc(sd.trigger_input)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">02 CORE ACTION</div><div class="ppt-card-txt">${esc(sd.core_action)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">03 OUTPUT / VALUE</div><div class="ppt-card-txt">${esc(sd.output_value)}</div></div>
      </div>
      <div class="ppt-bar-dark">${esc(sd.mvp_boundary)}</div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.source_footer)}</div>`;
  } else if (num === 6) {
    kicker = '06 / BEFORE -> AFTER';
    bodyHtml = `
      <div class="ppt-card-lbl" style="color:#475569;">${esc(sd.current_status)}</div>
      <div class="ppt-cols ppt-cols-4">
        ${[1, 2, 3, 4].map((i) => `<div class="ppt-card"><div class="ppt-card-txt">${esc(sd[`cur_${i}`])}</div></div>`).join('')}
      </div>
      <div class="ppt-card-lbl">PROPOSED EXPERIENCE</div>
      <div class="ppt-cols ppt-cols-4">
        ${[1, 2, 3, 4].map((i) => `<div class="ppt-card" style="${i >= 3 ? 'background:#e6f4f1; border-color:#99d5cc;' : ''}"><div class="ppt-card-txt">${esc(sd[`new_${i}`])}</div></div>`).join('')}
      </div>
      <div class="ppt-bar-dark">${esc(sd.takeaway_bar)}</div>`;
  } else if (num === 7) {
    kicker = '07 / INTERFACE CONCEPT (NOT A LIVE SCREEN)';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-3">
        <div class="ppt-card" style="border:3px solid #132238;">
          <div class="ppt-card-lbl">${esc(sd.product_name)}</div>
          <div class="ppt-card-txt">${esc(sd.screen1_context)}</div>
          <div class="ppt-card-sub">${esc(sd.screen1_input)}</div>
          <div class="ppt-wire-cta">${esc(sd.screen1_cta)}</div>
        </div>
        <div class="ppt-card" style="border:3px solid #132238;">
          <div class="ppt-card-lbl">${esc(sd.product_name)}</div>
          <div class="ppt-card-txt">${esc(sd.screen2_result)}</div>
          <div class="ppt-card-sub">${esc(sd.screen2_output)}</div>
          <div class="ppt-wire-cta">${esc(sd.screen2_cta)}</div>
        </div>
        <div style="display:flex; flex-direction:column; gap:10px;">
          <div class="ppt-card"><div class="ppt-card-lbl">USER VALUE</div><div class="ppt-card-txt">${esc(sd.user_value)}</div></div>
          <div class="ppt-card"><div class="ppt-card-lbl">TRUST / FALLBACK</div><div class="ppt-card-txt">${esc(sd.trust_fallback)}</div></div>
        </div>
      </div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.source_footer)}</div>`;
  } else if (num === 8) {
    kicker = '08 / VALIDATION EXPERIMENT';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-2">
        <div class="ppt-card"><div class="ppt-card-lbl">CONTROL / CURRENT</div><div class="ppt-card-txt">${esc(sd.control)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">TREATMENT / PILOT</div><div class="ppt-card-txt">${esc(sd.treatment)}</div></div>
      </div>
      <div class="ppt-card ppt-cols ppt-cols-2">
        <div><div class="ppt-card-lbl">PRIMARY METRIC</div><div class="ppt-card-txt">${esc(sd.primary_metric)}</div></div>
        <div><div class="ppt-card-lbl">GUARDRAILS</div><div class="ppt-card-txt">${esc(sd.guardrails)}</div></div>
      </div>
      <div style="font-size:11px; color:#64748b;">${esc(sd.source_footer)}</div>`;
  } else if (num === 9) {
    kicker = '09 / 30 / 60 / 90-DAY PLAN';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-3">
        <div class="ppt-card"><div class="ppt-card-lbl">DAYS 01-30 · VALIDATE</div><div class="ppt-card-txt">${esc(sd.days_1_30)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">DAYS 31-60 · PILOT</div><div class="ppt-card-txt">${esc(sd.days_31_60)}</div></div>
        <div class="ppt-card"><div class="ppt-card-lbl">DAYS 61-90 · DECIDE</div><div class="ppt-card-txt">${esc(sd.days_61_90)}</div></div>
      </div>
      <div class="ppt-bar-dark">DECISION GATE: ${esc(sd.decision_gate)}</div>`;
  } else if (num === 10) {
    kicker = '10 / WHY ME';
    bodyHtml = `
      <div class="ppt-cols ppt-cols-3">
        ${[1, 2, 3].map((i) => `
          <div class="ppt-card">
            <div class="ppt-card-lbl">${esc(sd[`skill_${i}`])}</div>
            <div class="ppt-card-txt">${esc(sd[`result_${i}`])}</div>
            <div class="ppt-card-sub">${esc(sd[`context_${i}`])}</div>
          </div>`).join('')}
      </div>
      <div style="font-size:16px; font-weight:700; margin-top:4px;">I'd love 15 minutes to walk you through this idea and hear your thoughts.</div>
      <div style="font-size:12px; opacity:0.8;">${esc(sd.contact_line)}</div>`;
  }

  return {
    dark: num === 1 || num === 10,
    notes: sd.notes || '',
    html: `
      <div><div class="ppt-kicker">${kicker}</div><div class="ppt-h1">${esc(title)}</div></div>
      <div class="ppt-body">${bodyHtml}</div>
      <div class="ppt-foot"><span>${foot}</span><span>${pg}</span></div>`,
  };
}

function renderPptSlide() {
  const pkt = state.pptPacket;
  if (!pkt) return;
  const num = state.pptSlideIdx + 1;
  const view = buildSlideHtml(pkt, num);
  const canvas = $('#ppt-slide-canvas');
  canvas.className = `ppt-canvas ${view.dark ? 'dark' : 'light'}`;
  canvas.innerHTML = view.html;
  $('#ppt-counter').textContent = `${String(num).padStart(2, '0')} / 10`;
  $('#ppt-notes-bar').innerHTML = `<strong>Speaker Notes (Slide ${num}):</strong> ${esc(view.notes || 'None')}`;
  $$('.ppt-thumb').forEach((b, idx) => b.classList.toggle('active', idx === state.pptSlideIdx));
  $('#ppt-prev').disabled = state.pptSlideIdx === 0;
  $('#ppt-next').disabled = state.pptSlideIdx === 9;
}

function _packetDownloadHref(pkt) {
  if (pkt?.pptx_base64) {
    try {
      const bin = atob(pkt.pptx_base64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
      const blob = new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.presentationml.presentation' });
      return URL.createObjectURL(blob);
    } catch {
      // fall back to server URL
    }
  }
  return (pkt?.download_urls || {})['deck.pptx'] || '#';
}

function openPptPreview(pkt) {
  state.pptPacket = pkt;
  state.pptSlideIdx = 0;
  $('#ppt-viewer-title').textContent = `${pkt.company || ''} — ${pkt.feature_name || '10-Slide Deck'}`;
  $('#ppt-viewer-sub').textContent = pkt.role || '';
  const dl = $('#ppt-download-link');
  dl.href = _packetDownloadHref(pkt);
  dl.setAttribute('download', 'deck.pptx');
  const labels = ['01 Opportunity', '02 Observation', '03 Evidence', '04 Business Case', '05 Solution', '06 Before/After', '07 Mockup', '08 Experiment', '09 30/60/90', '10 Why Me'];
  $('#ppt-thumbs').innerHTML = labels.map((lbl, idx) => `<button class="ppt-thumb" data-s="${idx}">${lbl}</button>`).join('');
  $$('.ppt-thumb').forEach((b) => b.addEventListener('click', () => { state.pptSlideIdx = Number(b.dataset.s); renderPptSlide(); }));
  renderPptSlide();
  $('#ppt-modal').classList.remove('hidden');
}

function renderJobDetail(detail) {
  const pane = $('#job-detail');
  if (!detail) {
    pane.innerHTML = `<div class="empty-detail"><h3>Select a job to inspect</h3><p>Shortlist a role to run Step 1 (12+ public web searches + 5 ranked ideas), then pick an idea for Step 2 (10-slide PPTX from your template).</p></div>`;
    return;
  }

  const parts = detail.parts || {};
  const partLabels = [['fit', 'Fit'], ['problem', 'Problem'], ['edge', 'Edge'], ['reachable', 'Reachable'], ['timing', 'Timing']];
  const partsHtml = partLabels.some(([k]) => parts[k])
    ? `<div class="section">
        <div class="section-title">Reply Chance Breakdown</div>
        <div class="parts-grid">
          ${partLabels.map(([k, lbl]) => parts[k] ? `<div class="part-box"><div class="lbl">${lbl}</div><div class="val">${parts[k].score}/${parts[k].max}</div></div>` : '').join('')}
        </div>
      </div>`
    : '';

  const newsHtml = (detail.news_links || []).length
    ? `<div class="section">
        <div class="section-title">Dated Company Headlines</div>
        <div class="news-list">
          ${detail.news_links.map((n) => `<a href="${esc(n.url)}" target="_blank" rel="noreferrer">${esc(n.title)} ↗</a>`).join('')}
        </div>
      </div>`
    : '';

  const shortlistLabel = detail.stage === 'Shortlisted' || detail.stage === 'Finalized' ? 'Shortlisted ✓' : 'Shortlist & Run Step 1';

  pane.innerHTML = `
    <div class="detail-header">
      <div>
        <div class="detail-company">${esc(detail.company)} · <span class="stage-badge stage-${esc(detail.stage)}">${esc(detail.stage)}</span></div>
        <h2 class="detail-title">${esc(detail.role)}</h2>
        <div class="detail-sub">
          <span class="score-chip band-${esc(detail.band)}">Reply chance ${esc(detail.reply_chance)}/100 (${esc(detail.band)})</span>
          <span>Fit ${esc(detail.fit)}%</span>
          ${detail.location ? `<span>· ${esc(detail.location)}</span>` : ''}
          ${detail.posted ? `<span>· Posted ${esc(detail.posted)}</span>` : ''}
          ${detail.added ? `<span>· Added ${esc(detail.added)}</span>` : ''}
        </div>
      </div>
      <div class="detail-actions">
        ${detail.website ? `<a class="btn btn-sm" href="${esc(detail.website)}" target="_blank" rel="noreferrer">Website ↗</a>` : ''}
        ${detail.link ? `<a class="btn btn-sm" href="${esc(detail.link)}" target="_blank" rel="noreferrer">JD Link ↗</a>` : ''}
        ${detail.apply && detail.apply !== detail.link ? `<a class="btn btn-sm" href="${esc(detail.apply)}" target="_blank" rel="noreferrer">Apply ↗</a>` : ''}
        <button class="btn btn-sm btn-primary" id="btn-shortlist">${shortlistLabel}</button>
        <button class="btn btn-sm" id="btn-finalize">Finalize</button>
        <button class="btn btn-sm" id="btn-promote-tracker">+ Tracker</button>
        ${detail.stage !== 'Skipped'
          ? `<button class="btn btn-sm btn-danger" id="btn-skip">Skip</button>`
          : `<button class="btn btn-sm" id="btn-inbox">Restore</button>`}
      </div>
    </div>

    <div class="section">
      <div class="section-title">Master Prompt Inputs (Auto-Fetched)</div>
      <div class="parts-grid">
        <div class="part-box"><div class="lbl">Company</div><div class="val" style="font-size:13px;">${esc(detail.company || '—')}</div></div>
        <div class="part-box"><div class="lbl">Website</div><div class="val" style="font-size:13px;">${detail.website ? `<a href="${esc(detail.website)}" target="_blank" rel="noreferrer">${esc(detail.website)}</a>` : 'Auto-detect on Step 1'}</div></div>
        <div class="part-box"><div class="lbl">Role</div><div class="val" style="font-size:13px;">${esc(detail.role || '—')}</div></div>
        <div class="part-box"><div class="lbl">JD Link</div><div class="val" style="font-size:13px;">${detail.link ? `<a href="${esc(detail.link)}" target="_blank" rel="noreferrer">Open JD ↗</a>` : '—'}</div></div>
        <div class="part-box"><div class="lbl">About Me (Resume)</div><div class="val" style="font-size:13px;">${state.profileIsSample ? 'Sample (upload .tex)' : 'Loaded ✓'}</div></div>
      </div>
    </div>

    ${detail.chosen_idea ? `<div class="section"><div class="section-title">Chosen Idea</div><div class="callout">${esc(detail.chosen_idea)}</div></div>` : ''}
    ${partsHtml}

    <div class="section">
      <div class="section-title">Screening Reasons</div>
      <ul class="reasons-list">${(detail.reasons || []).map((r) => `<li>${esc(r)}</li>`).join('') || '<li>No screening reasons recorded.</li>'}</ul>
    </div>

    ${detail.hypothesis ? `<div class="section"><div class="section-title">Initial Product Hypothesis</div><div class="callout">${esc(detail.hypothesis)}</div></div>` : ''}
    ${newsHtml}
    ${renderStep1Section(detail)}
    ${renderStep2Section(detail)}

    ${detail.job_text ? `
      <div class="section">
        <div class="section-title">Full Job Description</div>
        <div class="jd-box">${esc(detail.job_text)}</div>
      </div>` : ''}
  `;

  $('#btn-shortlist')?.addEventListener('click', () => handleShortlist(detail.id));
  $('#btn-finalize')?.addEventListener('click', () => handleStageChange(detail.id, 'Finalized'));
  $('#btn-skip')?.addEventListener('click', () => handleStageChange(detail.id, 'Skipped'));
  $('#btn-inbox')?.addEventListener('click', () => handleStageChange(detail.id, 'Inbox'));
  $('#btn-gen-ideas')?.addEventListener('click', () => handleGenerateIdeas(detail.id, false));
  $('#btn-regen-ideas')?.addEventListener('click', () => handleGenerateIdeas(detail.id, true));
  $('#btn-build-packet')?.addEventListener('click', () => handleBuildPacket(detail.id, detail.ideas_doc?.selected_index || 1, $('#input-custom-idea')?.value?.trim() || null));
  $('#btn-preview-ppt')?.addEventListener('click', () => openPptPreview(detail.packet));
  $('#btn-go-build')?.addEventListener('click', () => handlePickIdea(detail.id, 1, true, $('#input-custom-idea')?.value?.trim() || null));
  $('#btn-custom-build')?.addEventListener('click', () => {
    const custom = $('#input-custom-idea')?.value?.trim();
    if (!custom) return toast('Enter your custom idea or tweak first', true);
    const idx = detail.ideas_doc?.selected_index || 1;
    handlePickIdea(detail.id, idx, true, custom);
  });
  $('#btn-promote-tracker')?.addEventListener('click', () => handlePromoteToTracker(detail));

  $$('.btn-pick-idea').forEach((btn) => {
    btn.addEventListener('click', () => handlePickIdea(detail.id, Number(btn.dataset.idx), false, null));
  });
  $$('.btn-pick-build').forEach((btn) => {
    btn.addEventListener('click', () => handlePickIdea(detail.id, Number(btn.dataset.idx), true, $('#input-custom-idea')?.value?.trim() || null));
  });
  $$('.btn-copy').forEach((btn) => {
    btn.addEventListener('click', async () => {
      await navigator.clipboard.writeText(btn.dataset.copy || '');
      toast('Copied message to clipboard');
    });
  });
}

async function selectJob(id, forceRefresh = false) {
  state.selectedId = id;
  renderJobList();
  const base = state.shortlist.find((j) => j.id === id);
  if (state.detailCache[id] && !forceRefresh) {
    renderJobDetail({ ...base, ...state.detailCache[id] });
    return;
  }
  renderJobDetail(base || null);
  try {
    const detail = await api(`/api/jobs/${encodeURIComponent(id)}${forceRefresh ? '?refresh=1' : ''}`);
    state.detailCache[id] = detail;
    if (state.selectedId === id) renderJobDetail(detail);
  } catch (err) {
    toast(`Failed loading job details: ${err.message}`, true);
  }
}

function mergeUpdatedJob(updated) {
  const idx = state.shortlist.findIndex((j) => j.id === updated.id);
  if (idx >= 0) state.shortlist[idx] = { ...state.shortlist[idx], ...updated };
  if (state.detailCache[updated.id]) {
    state.detailCache[updated.id] = { ...state.detailCache[updated.id], ...updated };
  }
  updateCounts();
  renderJobList();
  if (state.selectedId === updated.id) {
    renderJobDetail({ ...(state.detailCache[updated.id] || {}), ...updated });
  }
}

async function _maybeRunDeferredReview(id, packetInfo) {
  if (!packetInfo || packetInfo.review?.status !== 'deferred') return;
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  try {
    const refined = await api(`/api/jobs/${encodeURIComponent(id)}/review`, {
      method: 'POST',
      body: JSON.stringify({ job_card: cur, ideas_doc: cur?.ideas_doc, deck_spec: packetInfo.deck_spec }),
    });
    const latest = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
    mergeUpdatedJob({ ...latest, has_packet: true, packet: refined });
    toast('Second-model clarity review complete & PPTX updated!');
  } catch {
    // keep the already-built PPTX cleanly
  }
}

async function handleShortlist(id) {
  state.busyIds.add(id);
  const website = $('#input-website')?.value?.trim() || null;
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  renderJobDetail(cur);
  try {
    const updated = await api(`/api/jobs/${encodeURIComponent(id)}/stage`, {
      method: 'POST',
      body: JSON.stringify({ stage: 'Shortlisted', generate_ideas: true, model: state.selectedModel, website, job_card: cur }),
    });
    state.busyIds.delete(id);
    mergeUpdatedJob(updated);
    toast('Step 1 complete: shortlisted & 5 ranked ideas ready!');
  } catch (err) {
    state.busyIds.delete(id);
    renderJobDetail(state.detailCache[id] || state.shortlist.find((j) => j.id === id));
    toast(`Step 1 failed: ${err.message}`, true);
  }
}

async function handleStageChange(id, stage) {
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  try {
    const updated = await api(`/api/jobs/${encodeURIComponent(id)}/stage`, {
      method: 'POST',
      body: JSON.stringify({ stage, model: state.selectedModel, job_card: cur }),
    });
    mergeUpdatedJob(updated);
    toast(`Moved to ${stage}`);
  } catch (err) {
    toast(`Update failed: ${err.message}`, true);
  }
}

async function handleGenerateIdeas(id, regenerate) {
  state.busyIds.add(id);
  const website = $('#input-website')?.value?.trim() || null;
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  renderJobDetail(cur);
  try {
    const ideasDoc = await api(`/api/jobs/${encodeURIComponent(id)}/ideas`, {
      method: 'POST',
      body: JSON.stringify({ regenerate, model: state.selectedModel, website, job_card: cur }),
    });
    state.busyIds.delete(id);
    const updated = { ...(state.detailCache[id] || state.shortlist.find((j) => j.id === id)), has_ideas: true, ideas_doc: ideasDoc };
    mergeUpdatedJob(updated);
    toast('Step 1 complete: research brief & 5 ranked ideas ready!');
  } catch (err) {
    state.busyIds.delete(id);
    renderJobDetail(state.detailCache[id] || state.shortlist.find((j) => j.id === id));
    toast(`Step 1 failed: ${err.message}`, true);
  }
}

async function handlePickIdea(id, index, buildDeck, customIdea) {
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  // Optimistically mark the selected idea so the user sees immediate confirmation
  if (cur && cur.ideas_doc) {
    cur.ideas_doc.selected_index = index;
    const chosenObj = (cur.ideas_doc.ideas || []).find((i) => i.index === index);
    if (buildDeck) {
      state.packetBusyIds.add(id);
      state.buildingIdeaIndex[id] = index;
      toast(`Picked Idea #${index}${chosenObj ? ` (${chosenObj.feature_name || chosenObj.title})` : ''} — building 10-slide PPTX...`);
    }
  } else if (buildDeck) {
    state.packetBusyIds.add(id);
    state.buildingIdeaIndex[id] = index;
    toast(`Picked Idea #${index} — building 10-slide PPTX...`);
  }
  renderJobDetail(cur);
  if (buildDeck) {
    document.getElementById('step2-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  try {
    const updated = await api(`/api/jobs/${encodeURIComponent(id)}/select_idea`, {
      method: 'POST',
      body: JSON.stringify({
        index,
        finalize: true,
        build_deck: buildDeck,
        custom_idea: customIdea,
        model: state.selectedModel,
        job_card: cur,
        ideas_doc: cur?.ideas_doc,
      }),
    });
    state.packetBusyIds.delete(id);
    delete state.buildingIdeaIndex[id];
    mergeUpdatedJob(updated);
    toast(buildDeck ? `Step 2 complete: 10-slide PPTX ready for Idea #${index}!` : `Picked Idea #${index} & finalized`);
    if (buildDeck && updated.packet) _maybeRunDeferredReview(id, updated.packet);
  } catch (err) {
    state.packetBusyIds.delete(id);
    delete state.buildingIdeaIndex[id];
    renderJobDetail(state.detailCache[id] || state.shortlist.find((j) => j.id === id));
    toast(`Failed: ${err.message}`, true);
  }
}

async function handleBuildPacket(id, selectedIndex = null, customIdea = null) {
  state.packetBusyIds.add(id);
  state.buildingIdeaIndex[id] = selectedIndex || 1;
  const cur = state.detailCache[id] || state.shortlist.find((j) => j.id === id);
  renderJobDetail(cur);
  try {
    const packetInfo = await api(`/api/jobs/${encodeURIComponent(id)}/packet`, {
      method: 'POST',
      body: JSON.stringify({
        model: state.selectedModel,
        selected_index: selectedIndex,
        custom_idea: customIdea,
        job_card: cur,
        ideas_doc: cur?.ideas_doc,
      }),
    });
    state.packetBusyIds.delete(id);
    delete state.buildingIdeaIndex[id];
    const updated = { ...(state.detailCache[id] || state.shortlist.find((j) => j.id === id)), has_packet: true, packet: packetInfo };
    mergeUpdatedJob(updated);
    toast('Built 10-slide editable PPTX & outreach messages!');
    _maybeRunDeferredReview(id, packetInfo);
  } catch (err) {
    state.packetBusyIds.delete(id);
    delete state.buildingIdeaIndex[id];
    renderJobDetail(state.detailCache[id] || state.shortlist.find((j) => j.id === id));
    toast(`Step 2 failed: ${err.message}`, true);
  }
}

async function handlePromoteToTracker(detail) {
  const email = window.prompt(`Optional contact email for ${detail.company} (leave blank if unknown):`, '') ?? null;
  if (email === null) return;
  try {
    const row = await api('/api/tracker', {
      method: 'POST',
      body: JSON.stringify({ name: `${detail.company} · ${detail.role}`, company: detail.company, email: email.trim(), status: 'To send' }),
    });
    state.tracker.unshift(row);
    updateCounts();
    renderTracker();
    toast('Added to Outreach Tracker in Notion');
  } catch (err) {
    toast(`Tracker add failed: ${err.message}`, true);
  }
}

function renderTracker() {
  const tbody = $('#tracker-tbody');
  if (!state.tracker.length) {
    tbody.innerHTML = `<tr><td colspan="6" class="muted">No outreach entries in ApplyBot Tracker yet.</td></tr>`;
    return;
  }
  const statuses = ['To send', 'Sent', 'Replied', 'Bounced'];
  tbody.innerHTML = state.tracker
    .map((r) => `
      <tr data-id="${esc(r.id)}">
        <td><strong>${esc(r.name)}</strong></td>
        <td>${esc(r.company)}</td>
        <td>${esc(r.email || '—')}</td>
        <td>
          <select class="inline-select tracker-status" data-id="${esc(r.id)}">
            ${statuses.map((s) => `<option value="${s}" ${r.status === s ? 'selected' : ''}>${s}</option>`).join('')}
          </select>
        </td>
        <td>${esc(r.sent_at || '—')}</td>
        <td>${esc(r.reply_at || '—')}</td>
      </tr>`)
    .join('');

  $$('.tracker-status').forEach((sel) => {
    sel.addEventListener('change', async () => {
      try {
        const updated = await api(`/api/tracker/${encodeURIComponent(sel.dataset.id)}`, {
          method: 'PATCH',
          body: JSON.stringify({ status: sel.value }),
        });
        const idx = state.tracker.findIndex((x) => x.id === updated.id);
        if (idx >= 0) state.tracker[idx] = updated;
        renderTracker();
        toast(`Tracker status updated to ${updated.status}`);
      } catch (err) {
        toast(`Failed updating tracker: ${err.message}`, true);
      }
    });
  });
}

function renderOps() {
  const att = $('#attention-list');
  if (!state.attention.length) {
    att.innerHTML = `<div class="empty-state">No items need attention.</div>`;
  } else {
    att.innerHTML = state.attention
      .map((a) => `
        <div class="ops-item">
          <div>
            <strong>${esc(a.name)}</strong>
            <div class="muted">${esc(a.source)} · ${esc(a.when)}</div>
            <div style="font-size:12.5px; margin-top:4px;">${esc(a.error)}</div>
          </div>
          <label style="display:flex; align-items:center; gap:6px; font-size:12.5px; cursor:pointer;">
            <input type="checkbox" class="att-done" data-id="${esc(a.id)}" ${a.done ? 'checked' : ''} /> Done
          </label>
        </div>`)
      .join('');
    $$('.att-done').forEach((cb) => {
      cb.addEventListener('change', async () => {
        try {
          const updated = await api(`/api/attention/${encodeURIComponent(cb.dataset.id)}`, {
            method: 'PATCH',
            body: JSON.stringify({ done: cb.checked }),
          });
          const idx = state.attention.findIndex((x) => x.id === updated.id);
          if (idx >= 0) state.attention[idx] = updated;
          updateCounts();
          toast(cb.checked ? 'Marked resolved in Notion' : 'Reopened in Notion');
        } catch (err) {
          toast(`Update failed: ${err.message}`, true);
        }
      });
    });
  }

  const runsEl = $('#runs-list');
  const combined = state.local_runs.length ? state.local_runs : state.runs;
  if (!combined.length) {
    runsEl.innerHTML = `<div class="empty-state">No runs recorded yet.</div>`;
  } else {
    runsEl.innerHTML = combined
      .slice(0, 20)
      .map((r) => `
        <div class="ops-item">
          <div><strong>${esc(r.event || r.name)}</strong><div class="muted">${esc(r.ref || '')} · ${esc(r.ts || r.when || '')}</div></div>
          <span class="stage-badge">${esc(r.count ?? 0)}</span>
        </div>`)
      .join('');
  }
}

function _cacheKey(user) {
  return `applybot_ui_cache_v1_${user || ''}`;
}

function _saveLocalUiCache() {
  if (!state.username) return;
  try {
    localStorage.setItem(_cacheKey(state.username), JSON.stringify({
      shortlist: (state.shortlist || []).slice(0, 60),
      tracker: (state.tracker || []).slice(0, 60),
    }));
  } catch {
    // ignore storage quota
  }
}

function _loadLocalUiCache() {
  if (!state.username) return null;
  try {
    const raw = localStorage.getItem(_cacheKey(state.username));
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

async function syncAll() {
  if (!state.authenticated) return;
  const btn = $('#btn-refresh');
  btn.disabled = true;
  btn.textContent = 'Syncing...';
  try {
    const data = await api('/api/state');
    let shortlist = data.shortlist || [];
    let tracker = data.tracker || [];
    if (!shortlist.length) {
      const cached = _loadLocalUiCache();
      if (cached && Array.isArray(cached.shortlist) && cached.shortlist.length) {
        try {
          const hyd = await api('/api/jobs/hydrate', {
            method: 'POST',
            body: JSON.stringify({ shortlist: cached.shortlist, tracker: cached.tracker || [] }),
          });
          shortlist = hyd.shortlist || cached.shortlist;
          if (!tracker.length && Array.isArray(hyd.tracker)) tracker = hyd.tracker;
        } catch {
          shortlist = cached.shortlist;
        }
      }
    }
    state.shortlist = shortlist;
    state.tracker = tracker;
    if (state.shortlist.length || state.tracker.length) _saveLocalUiCache();
    state.attention = data.attention || [];
    state.runs = data.runs || [];
    state.local_runs = data.local_runs || [];
    state.lastRunOutput = (data.run_status && data.run_status.output) || '';
    const logEl = $('#last-run-log');
    if (logEl) {
      logEl.textContent = state.lastRunOutput;
      logEl.classList.toggle('hidden', !state.lastRunOutput);
    }
    renderTopControls(data);
    updateCounts();
    renderJobList();
    renderTracker();
    renderOps();
    if (data.notion_error && data.notion_configured) toast(`Notion notice (UI store active): ${data.notion_error}`, true);
    const visible = filteredJobs();
    if (!state.selectedId && visible.length) selectJob(visible[0].id);
    else if (state.selectedId) selectJob(state.selectedId);
    updateRunBanner(data.run_status);
  } catch (err) {
    if (/Authentication/i.test(err.message)) {
      state.authenticated = false;
      $('#auth-overlay').classList.remove('hidden');
      return;
    }
    toast(`Refresh failed: ${err.message}`, true);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Refresh';
  }
}

function renderKeyStatuses() {
  $('#keys-username').textContent = state.username || '';
  for (const [k, info] of Object.entries(state.keysMasked || {})) {
    const el = $(`#st-${k}`);
    if (el) el.textContent = info.configured ? `Configured (${info.preview})` : 'Not set';
  }
}

async function checkAuthAndBoot() {
  try {
    const me = await api('/api/auth/me');
    if (me.authenticated) {
      state.authenticated = true;
      state.username = me.username;
      state.keysMasked = me.keys_masked || {};
      $('#auth-overlay').classList.add('hidden');
      await syncAll();
    } else {
      state.authenticated = false;
      $('#auth-hint').textContent = (me.accounts || []).length
        ? `Available accounts: ${me.accounts.join(', ')}`
        : 'Create an account to get started.';
      $('#auth-overlay').classList.remove('hidden');
    }
  } catch (err) {
    toast(`Auth check failed: ${err.message}`, true);
  }
}

function updateRunBanner(status) {
  const el = $('#run-banner');
  if (!status || !status.running) {
    el.classList.add('hidden');
    return false;
  }
  el.textContent = `Running ${status.task}...`;
  el.classList.remove('hidden');
  return true;
}

function _extractRunError(st) {
  const lines = String(st?.output || '').trim().split('\n').map((s) => s.trim()).filter(Boolean);
  return lines.length ? lines[lines.length - 1].slice(0, 180) : '';
}

async function triggerRun(task) {
  const btn = task === 'sweep' ? $('#btn-run-sweep') : $('#btn-run-radar');
  const origLabel = btn ? btn.textContent : '';
  const resetBtn = () => {
    if (btn) { btn.disabled = false; btn.textContent = origLabel; }
  };
  if (btn) {
    btn.disabled = true;
    btn.textContent = task === 'sweep' ? 'Fetching...' : 'Checking...';
  }
  const finishRun = (st) => {
    resetBtn();
    if (Array.isArray(st?.shortlist)) {
      state.shortlist = st.shortlist;
      if (Array.isArray(st.tracker)) state.tracker = st.tracker;
      _saveLocalUiCache();
      updateCounts();
      renderJobList();
    }
    if (st?.output) {
      const logEl = $('#last-run-log');
      if (logEl) { logEl.textContent = st.output; logEl.classList.remove('hidden'); }
    }
    const summaryLine = _extractRunError(st);
    toast(
      st?.exit_code === 0
        ? (summaryLine || `${task} finished — loaded curated jobs`)
        : `${task} failed (exit ${st?.exit_code})${summaryLine ? `: ${summaryLine}` : ''}`,
      st?.exit_code !== 0,
    );
    syncAll();
  };
  try {
    const status = await api('/api/run', { method: 'POST', body: JSON.stringify({ task }) });
    if (!updateRunBanner(status)) {
      finishRun(status);
      return;
    }
    toast(task === 'sweep' ? 'Fetching curated jobs into UI...' : 'Checking dream-company headlines...');
    const timer = setInterval(async () => {
      try {
        const st = await api('/api/run/status');
        if (!updateRunBanner(st)) {
          clearInterval(timer);
          finishRun(st);
        }
      } catch (pollErr) {
        clearInterval(timer);
        resetBtn();
        toast(`Status poll failed: ${pollErr.message}`, true);
      }
    }, 1500);
  } catch (err) {
    resetBtn();
    toast(`Could not start ${task}: ${err.message}`, true);
  }
}

function _readProfileMetaInputs() {
  return {
    full_name: ($('#prof-full-name')?.value || '').trim(),
    email: ($('#prof-email')?.value || '').trim(),
    linkedin: ($('#prof-linkedin')?.value || '').trim(),
    target_role: ($('#prof-target-role')?.value || '').trim(),
    bio: ($('#prof-bio')?.value || '').trim(),
  };
}

function _fillProfileModal(prof) {
  const meta = prof?.meta || {};
  $('#profile-username').textContent = state.username ? `@${state.username}` : '';
  if ($('#prof-full-name')) $('#prof-full-name').value = meta.full_name || prof?.name || '';
  if ($('#prof-email')) $('#prof-email').value = meta.email || '';
  if ($('#prof-linkedin')) $('#prof-linkedin').value = meta.linkedin || '';
  if ($('#prof-target-role')) $('#prof-target-role').value = meta.target_role || '';
  if ($('#prof-bio')) $('#prof-bio').value = meta.bio || '';
  $('#profile-textarea').value = prof?.latex || prof?.text || '';
}

async function saveProfilePayload(text, filename = '') {
  const saved = await api('/api/profile', {
    method: 'POST',
    body: JSON.stringify({ text, filename, meta: _readProfileMetaInputs() }),
  });
  state.profileIsSample = !!saved.is_sample;
  if (saved.name) state.candidateName = saved.name;
  $('#btn-profile').textContent = state.profileIsSample ? 'Resume (Upload .tex)' : 'Resume ✓';
  _fillProfileModal(saved);
  $('#profile-status-note').textContent = saved.has_latex
    ? `Saved for @${state.username || 'account'}: LaTeX (.tex) parsed & profile synced.`
    : `Saved account profile for @${state.username || 'account'}!`;
  if (state.selectedId) renderJobDetail(state.detailCache[state.selectedId] || state.shortlist.find((j) => j.id === state.selectedId));
  toast(saved.has_latex ? `Saved LaTeX & profile for @${state.username || 'account'}!` : `Saved profile for @${state.username || 'account'}!`);
}

function _fillFiltersModal(flt, presets = state.filterPresets, allSources = state.allSources) {
  if (!flt) return;
  $('#filters-username').textContent = state.username ? `@${state.username}` : '';
  const pbar = $('#filter-presets-bar');
  if (pbar && Object.keys(presets || {}).length) {
    pbar.innerHTML = Object.entries(presets).map(([id, p]) => `<button type="button" class="btn btn-ghost btn-sm flt-preset" data-preset="${esc(id)}">${esc(p.label)}</button>`).join('');
    pbar.querySelectorAll('.flt-preset').forEach((b) => {
      b.addEventListener('click', () => {
        const merged = { ...flt, ...(presets[b.dataset.preset]?.filters || {}) };
        _fillFiltersModal(merged, presets, allSources);
        toast(`Applied preset: ${presets[b.dataset.preset]?.label}`);
      });
    });
  }
  $('#flt-work-mode').value = flt.work_mode || 'remote_or_onsite';
  $('#flt-exp-min').value = flt.min_experience_years ?? 0;
  $('#flt-exp-max').value = flt.max_experience_years ?? 3;
  $('#flt-shortlist-size').value = flt.shortlist_size ?? 20;
  $('#flt-max-co').value = flt.max_per_company ?? 2;
  $('#flt-curated-only').checked = flt.curated_only !== false;
  $('#flt-global-remote').checked = flt.allow_global_remote !== false;
  $('#flt-unspec-exp').checked = flt.include_unspecified_experience !== false;
  $('#flt-sched-8am').checked = flt.schedule_8am_enabled !== false;
  $('#flt-loc-inc').value = (flt.locations_include || []).join(', ');
  $('#flt-loc-exc').value = (flt.locations_exclude || []).join(', ');
  $('#flt-title-inc').value = (flt.title_include || []).join(', ');
  $('#flt-title-exc').value = (flt.title_exclude || []).join(', ');
  $('#flt-desc-inc').value = (flt.description_include || []).join(', ');
  $('#flt-desc-exc').value = (flt.description_exclude || []).join(', ');
  $('#flt-age-ats').value = flt.max_age_ats_days ?? 45;
  $('#flt-age-search').value = flt.max_age_search_days ?? 21;
  $('#flt-min-words').value = flt.min_description_words ?? 40;
  const enabledSet = new Set(flt.enabled_sources || allSources || []);
  const sbox = $('#flt-sources-box');
  if (sbox) {
    sbox.innerHTML = (allSources || []).map((src) =>
      `<label style="display:flex;align-items:center;gap:4px;cursor:pointer;"><input type="checkbox" class="flt-src-chk" value="${esc(src)}" ${enabledSet.has(src) ? 'checked' : ''} /> ${esc(src)}</label>`
    ).join('');
  }
  const lastRun = flt.last_scheduled_run_date ? ` Last 8 AM run: ${flt.last_scheduled_run_date}.` : '';
  $('#flt-sched-note').innerHTML = `Trigger runs daily at <strong>08:00 AM IST</strong> (<code>30 2 * * *</code> via GitHub Actions, Vercel Cron <code>/api/cron/daily-fetch</code>, &amp; local UI server).${esc(lastRun)}`;
}

function _readFiltersModal() {
  const split = (id) => ($(id)?.value || '').split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
  const sources = Array.from(document.querySelectorAll('.flt-src-chk:checked')).map((c) => c.value);
  return {
    work_mode: $('#flt-work-mode').value,
    min_experience_years: Number($('#flt-exp-min').value || 0),
    max_experience_years: Number($('#flt-exp-max').value || 3),
    shortlist_size: Number($('#flt-shortlist-size').value || 20),
    max_per_company: Number($('#flt-max-co').value || 2),
    curated_only: $('#flt-curated-only').checked,
    allow_global_remote: $('#flt-global-remote').checked,
    include_unspecified_experience: $('#flt-unspec-exp').checked,
    schedule_8am_enabled: $('#flt-sched-8am').checked,
    locations_include: split('#flt-loc-inc'),
    locations_exclude: split('#flt-loc-exc'),
    title_include: split('#flt-title-inc'),
    title_exclude: split('#flt-title-exc'),
    description_include: split('#flt-desc-inc'),
    description_exclude: split('#flt-desc-exc'),
    max_age_ats_days: Number($('#flt-age-ats').value || 45),
    max_age_search_days: Number($('#flt-age-search').value || 21),
    min_description_words: Number($('#flt-min-words').value || 40),
    enabled_sources: sources,
  };
}

async function saveAccountFilters() {
  const payload = _readFiltersModal();
  const res = await api('/api/filters', { method: 'POST', body: JSON.stringify({ filters: payload }) });
  state.filters = res.filters;
  toast(`Saved curated filters for @${state.username || 'account'}!`);
  return res.filters;
}

function bindEvents() {
  $$('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      $$('.tab').forEach((t) => t.classList.remove('active'));
      $$('.view').forEach((v) => v.classList.remove('active'));
      tab.classList.add('active');
      $(`#view-${tab.dataset.tab}`).classList.add('active');
    });
  });

  $$('#stage-pills .pill').forEach((p) => {
    p.addEventListener('click', () => {
      $$('#stage-pills .pill').forEach((x) => x.classList.remove('active'));
      p.classList.add('active');
      state.stageFilter = p.dataset.stage;
      renderJobList();
    });
  });

  $('#model-select').addEventListener('change', (e) => {
    state.selectedModel = e.target.value;
    localStorage.setItem('applybot_model', state.selectedModel);
  });

  $('#btn-profile').addEventListener('click', async () => {
    $('#profile-modal').classList.remove('hidden');
    try {
      const prof = await api('/api/profile');
      _fillProfileModal(prof);
      $('#profile-status-note').textContent = prof.is_sample
        ? `No real resume saved for @${state.username || 'account'} yet. Add details or upload your .tex LaTeX file below.`
        : (prof.has_latex
          ? `LaTeX resume (.tex) & profile loaded for @${state.username || 'account'}.`
          : `Account profile loaded for @${state.username || 'account'}.`);
    } catch (err) {
      toast(`Failed loading profile: ${err.message}`, true);
    }
  });
  $('#btn-close-profile').addEventListener('click', () => $('#profile-modal').classList.add('hidden'));
  $('#btn-upload-profile-file').addEventListener('click', async () => {
    const f = $('#profile-file').files?.[0];
    if (!f) return toast('Choose a .tex, .md, or .txt file first', true);
    try {
      const content = await f.text();
      await saveProfilePayload(content, f.name);
      $('#profile-modal').classList.add('hidden');
    } catch (err) {
      toast(`Upload failed: ${err.message}`, true);
    }
  });
  $('#btn-save-profile').addEventListener('click', async () => {
    try {
      await saveProfilePayload($('#profile-textarea').value, '');
      $('#profile-modal').classList.add('hidden');
    } catch (err) {
      toast(`Failed saving profile: ${err.message}`, true);
    }
  });

  // PPT Slide Previewer controls
  $('#ppt-close').addEventListener('click', () => $('#ppt-modal').classList.add('hidden'));
  $('#ppt-prev').addEventListener('click', () => {
    if (state.pptSlideIdx > 0) { state.pptSlideIdx -= 1; renderPptSlide(); }
  });
  $('#ppt-next').addEventListener('click', () => {
    if (state.pptSlideIdx < 9) { state.pptSlideIdx += 1; renderPptSlide(); }
  });
  document.addEventListener('keydown', (e) => {
    if ($('#ppt-modal').classList.contains('hidden')) return;
    if (e.key === 'Escape') $('#ppt-modal').classList.add('hidden');
    if (e.key === 'ArrowLeft' && state.pptSlideIdx > 0) { state.pptSlideIdx -= 1; renderPptSlide(); }
    if (e.key === 'ArrowRight' && state.pptSlideIdx < 9) { state.pptSlideIdx += 1; renderPptSlide(); }
  });

  $('#search-input').addEventListener('input', (e) => { state.search = e.target.value; renderJobList(); });
  $('#band-filter').addEventListener('change', (e) => { state.bandFilter = e.target.value; renderJobList(); });
  $('#sort-select').addEventListener('change', (e) => { state.sortBy = e.target.value; renderJobList(); });

  $('#btn-refresh').addEventListener('click', syncAll);
  $('#btn-run-sweep').addEventListener('click', () => triggerRun('sweep'));
  $('#btn-run-radar').addEventListener('click', () => triggerRun('radar'));

  $('#tracker-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    try {
      const row = await api('/api/tracker', { method: 'POST', body: JSON.stringify(Object.fromEntries(fd.entries())) });
      state.tracker.unshift(row);
      e.target.reset();
      updateCounts();
      renderTracker();
      toast('Added entry to ApplyBot Tracker');
    } catch (err) {
      toast(`Failed adding entry: ${err.message}`, true);
    }
  });
  // Auth & Account API Keys
  $$('.auth-tab').forEach((btn) => {
    btn.addEventListener('click', () => {
      $$('.auth-tab').forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      state.authMode = btn.dataset.mode;
      $('#auth-submit').textContent = state.authMode === 'register' ? 'Create Account & Sign In' : 'Sign In';
    });
  });

  $('#auth-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const username = $('#auth-username').value.trim();
    const password = $('#auth-password').value;
    try {
      const endpoint = state.authMode === 'register' ? '/api/auth/register' : '/api/auth/login';
      const res = await api(endpoint, { method: 'POST', body: JSON.stringify({ username, password }) });
      state.authenticated = true;
      state.username = res.username;
      state.keysMasked = res.keys_masked || {};
      state.selectedId = null;
      state.detailCache = {};
      $('#auth-overlay').classList.add('hidden');
      $('#auth-password').value = '';
      await syncAll();
      toast(`Signed in as @${res.username}`);
    } catch (err) {
      toast(err.message, true);
    }
  });

  $('#btn-logout').addEventListener('click', async () => {
    await api('/api/auth/logout', { method: 'POST', body: '{}' });
    state.authenticated = false;
    state.username = null;
    state.shortlist = [];
    state.selectedId = null;
    state.detailCache = {};
    $('#user-badge').classList.add('hidden');
    $('#btn-logout').classList.add('hidden');
    checkAuthAndBoot();
  });

  $('#btn-filters').addEventListener('click', async () => {
    $('#filters-modal').classList.remove('hidden');
    try {
      const info = await api('/api/filters');
      state.filters = info.filters;
      state.filterPresets = info.presets || {};
      state.allSources = info.all_sources || [];
      _fillFiltersModal(info.filters, info.presets, info.all_sources);
    } catch (err) {
      toast(`Failed loading filters: ${err.message}`, true);
    }
  });
  $('#btn-close-filters').addEventListener('click', () => $('#filters-modal').classList.add('hidden'));
  $$('.flt-chip').forEach((chip) => {
    chip.addEventListener('click', () => {
      const inp = $('#flt-loc-inc');
      const cur = inp.value.split(/[,;\n]+/).map((s) => s.trim()).filter(Boolean);
      const city = chip.dataset.city;
      if (!cur.some((x) => x.toLowerCase() === city.toLowerCase())) {
        cur.push(city);
        inp.value = cur.join(', ');
      }
    });
  });
  $('#btn-save-filters').addEventListener('click', async () => {
    try {
      await saveAccountFilters();
      $('#filters-modal').classList.add('hidden');
    } catch (err) {
      toast(`Failed saving filters: ${err.message}`, true);
    }
  });
  $('#btn-save-and-sweep').addEventListener('click', async () => {
    try {
      await saveAccountFilters();
      $('#filters-modal').classList.add('hidden');
      await triggerRun('sweep');
    } catch (err) {
      toast(`Failed: ${err.message}`, true);
    }
  });

  $('#btn-keys').addEventListener('click', async () => {
    const info = await api('/api/account/keys');
    state.keysMasked = info.keys_masked || {};
    renderKeyStatuses();
    $('#keys-modal').classList.remove('hidden');
  });
  $('#btn-close-keys').addEventListener('click', () => $('#keys-modal').classList.add('hidden'));

  $$('.btn-clear-key').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const res = await api('/api/account/keys', { method: 'POST', body: JSON.stringify({ keys: { [btn.dataset.key]: '' } }) });
      state.keysMasked = res.keys_masked || {};
      renderKeyStatuses();
      syncAll();
      toast(`Cleared ${btn.dataset.key} from @${state.username}`);
    });
  });

  $('#keys-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const updates = {};
    for (const [k, v] of fd.entries()) {
      if (String(v).trim()) updates[k] = String(v).trim();
    }
    if (!Object.keys(updates).length) return toast('Enter at least one API key to save', true);
    try {
      const res = await api('/api/account/keys', { method: 'POST', body: JSON.stringify({ keys: updates }) });
      state.keysMasked = res.keys_masked || {};
      e.target.reset();
      renderKeyStatuses();
      $('#keys-modal').classList.add('hidden');
      await syncAll();
      toast(res.notion_error ? `Saved keys (Notion: ${res.notion_error})` : `Saved API keys for @${state.username}!`, !!res.notion_error);
    } catch (err) {
      toast(`Failed saving keys: ${err.message}`, true);
    }
  });

  bindEvents._bound = true;
}

bindEvents();
checkAuthAndBoot();
