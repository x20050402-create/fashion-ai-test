/* Report viewer only. Never starts generation or changes account/credit state. */
(() => {
  const labels = {PASS: '通过', WARNING: '轻微问题', FAIL: '发现问题', REVIEW: '待人工复核',
    NOT_CHECKED: '未检查', NOT_APPLICABLE: '不适用'};
  const priorities = {P0: '商品真实性', P1: '四图商品一致性', P2: '模特', P3: '摄影质量'};
  const severity = {CRITICAL: '严重', MAJOR: '重要', MINOR: '轻微', INFO: '提示'};
  const sources = {original_front: '商品正面原图', original_back: '商品背面原图',
    fashion_analysis: '商品分析', garment_lock: '商品保护资料', photography_plan: '摄影规划',
    model_reference: '模特体型描述', executed_prompts: '最终执行提示词', selection: '本次选择快照',
    image_1: '图1', image_2: '图2', image_3: '图3', image_4: '图4'};
  const confidence = {HIGH: '较明确', MEDIUM: '中等', LOW: '较低', UNKNOWN: '无法确认'};

  function node(tag, text = '', className = '') {
    const element = document.createElement(tag);
    element.textContent = text;
    element.className = className;
    return element;
  }

  function badge(status) {
    const safe = Object.hasOwn(labels, status) ? status : 'REVIEW';
    return node('span', labels[safe], `inspection-badge inspection-${safe.toLowerCase()}`);
  }

  function isImageSource(sourceId) {
    return sourceId === 'original_front' || sourceId === 'original_back' || /^image_[1-4]$/.test(sourceId || '');
  }

  function issue(check) {
    const item = node('li', '', 'inspection-issue');
    const imageLabel = (check.image_indexes || []).map(i => `图${i}`).join('、');
    const checkLabel = priorities[check.priority] || '检查项';
    const heading = node('p', `${imageLabel ? imageLabel + ' · ' : ''}${checkLabel} · ${severity[check.severity] || '提示'} `);
    heading.appendChild(badge(check.status));
    item.append(heading, node('p', typeof check.reason === 'string' ? check.reason : '需核对资料。'));
    if (typeof check.observation_reason === 'string' && check.observation_reason !== check.reason) {
      item.appendChild(node('p', `模型原始判断：${check.observation_reason}`, 'inspection-evidence'));
    }
    item.appendChild(node('p', `位置：${check.location || '待确认'}${check.location_uncertain ? '（位置不确定）' : ''}`));
    item.appendChild(node('p', `模型判断可信程度：${confidence[check.confidence_level] || '无法确认'}`));
    for (const evidence of (Array.isArray(check.evidence) ? check.evidence : [])) {
      const notVisible = isImageSource(evidence.source_id) && !evidence.visible ? '（不可见）' : '';
      item.appendChild(node('p', `依据：${sources[evidence.source_id] || '参考资料'}${notVisible} — ${evidence.detail || '待核对'}`, 'inspection-evidence'));
    }
    return item;
  }

  function checkGroup(title, checks, status) {
    const details = node('details', '', 'inspection-group');
    const summary = node('summary', `${title} `);
    summary.appendChild(badge(status));
    details.appendChild(summary);
    const rows = Array.isArray(checks) ? checks : [];
    const problems = rows.filter(check => ['WARNING', 'FAIL', 'REVIEW'].includes(check.status));
    if (!problems.length) {
      details.appendChild(node('p', '可验证项目未发现明确问题。'));
    } else {
      const list = node('ul');
      for (const check of problems) list.appendChild(issue(check));
      details.appendChild(list);
    }
    for (const check of rows.filter(c => ['NOT_CHECKED', 'NOT_APPLICABLE'].includes(c.status))) {
      details.appendChild(node('p', `${labels[check.status]}：${check.reason}`, 'inspection-note'));
    }
    for (const check of rows.filter(c => c.scope_note)) details.appendChild(node('p', check.scope_note, 'inspection-note'));
    details.appendChild(node('p', `已通过 ${rows.filter(c => c.status === 'PASS').length} 项 · 待复核 ${rows.filter(c => c.status === 'REVIEW').length} 项 · 未检查 ${rows.filter(c => c.status === 'NOT_CHECKED').length} 项 · 不适用 ${rows.filter(c => c.status === 'NOT_APPLICABLE').length} 项`, 'inspection-note'));
    return details;
  }

  function renderReport(panel, report, generationId) {
    const summary = node('p', '整体结论：');
    summary.appendChild(badge(report.overall_status));
    const authenticity = node('p', '商品真实性：');
    authenticity.appendChild(badge(report.product_authenticity_status));
    panel.append(summary, authenticity, node('p', report.inspection_summary || ''));
    const missing = Array.isArray(report.missing_sources) ? report.missing_sources : [];
    if (Array.isArray(report.available_sources)) {
      const inputs = node('details', '', 'inspection-group');
      inputs.appendChild(node('summary', `本次实际送入质检的资料（${report.available_sources.length}项）`));
      const provided = report.available_sources.map(key => sources[key] || '参考资料');
      inputs.appendChild(node('p', provided.length ? provided.join('、') : '没有可用输入资料。', 'inspection-note'));
      if (missing.length) {
        const absent = missing.map(key => sources[key] || '参考资料');
        inputs.appendChild(node('p', `本次未加载：${absent.join('、')}`, 'inspection-note'));
      }
      panel.appendChild(inputs);
    }
    if (Array.isArray(report.coverage_notes)) {
      if (report.coverage_notes.length) {
        const scope = node('details', '', 'inspection-group');
        scope.appendChild(node('summary', `检查范围说明（${report.coverage_notes.length}项，不计入人工复核）`));
        for (const note of report.coverage_notes) scope.appendChild(node('p', note.reason, 'inspection-note'));
        panel.appendChild(scope);
      }
      const requiredMissing = missing.filter(k => k.startsWith('original_') || k.startsWith('image_'));
      if (requiredMissing.length) panel.appendChild(node('p', `缺少图片依据：${requiredMissing.map(k => sources[k]).join('、')}。`, 'inspection-note'));
    } else if (missing.length) {
      panel.appendChild(node('p', `历史规则报告缺少参考资料：${missing.map(key => sources[key] || '参考资料').join('、')}。`, 'inspection-note'));
    }
    const references = node('div', '', 'inspection-references');
    for (const role of ['front', 'back']) {
      if (missing.includes(`original_${role}`)) continue;
      const link = node('a', `查看${sources[`original_${role}`]}`);
      link.href = `/api/generations/${encodeURIComponent(generationId)}/originals/${role}`;
      link.target = '_blank';
      link.rel = 'noopener';
      references.appendChild(link);
    }
    panel.appendChild(references);
    if (report.manual_review_required) {
      const reviews = (report.detected_issues || []).filter(check => check.status === 'REVIEW');
      panel.appendChild(node('p', '需要人工对照原图复核；质检结果不会自动修改或重新生成图片。', 'inspection-note'));
      panel.appendChild(checkGroup(`人工复核清单（${reviews.length}项）`, reviews, 'REVIEW'));
    }
    const grid = node('div', '', 'inspection-image-grid');
    for (const image of (report.image_results || [])) {
      const group = checkGroup(`图${image.image_index}`, image.checks, image.status);
      group.appendChild(node('p', `商品真实性：${labels[image.product_authenticity_status] || '待人工复核'}；摄影质量：${labels[image.photography_quality_status] || '待人工复核'}`));
      grid.appendChild(group);
    }
    panel.appendChild(grid);
    const cross = report.cross_image_results || [];
    const statuses = new Set(cross.map(check => check.status));
    const crossStatus = ['FAIL', 'REVIEW', 'WARNING', 'PASS'].find(status => statuses.has(status)) || 'REVIEW';
    panel.appendChild(checkGroup('四图一致性与模特', cross, crossStatus));
  }

  function mount(container, generationId) {
    if (!/^[0-9a-f]{32}$/.test(generationId || '')) return () => {};
    const panel = node('section', '', 'inspection-panel');
    panel.setAttribute('aria-label', 'AI摄影总监质检报告');
    container.appendChild(panel);
    const endpoint = `/api/generations/${encodeURIComponent(generationId)}/inspection`;
    let stopped = false, timer = null, controller = null, busy = false, polls = 0;

    function reset(message) {
      panel.replaceChildren(node('h3', 'AI 摄影总监质检'), node('p', message, 'inspection-note'));
    }

    function button(text, action) {
      const item = node('button', text, 'secondary-button');
      item.type = 'button';
      item.addEventListener('click', action);
      panel.appendChild(item);
      return item;
    }

    async function retry(row, item) {
      if (stopped || busy) return;
      if (!window.confirm('仅重新执行质检，不重新生成图片。重试可能再次产生模型调用费用，确定继续吗？')) return;
      busy = true;
      item.disabled = true;
      controller = new AbortController();
      try {
        const response = await fetch(`${endpoint}/retry`, {method: 'POST',
          headers: {'Content-Type': 'application/json'}, signal: controller.signal,
          body: JSON.stringify({inspection_id: row.inspection_id, state_version: row.state_version})});
        if (stopped) return;
        if (response.status === 401) { window.location.href = '/login'; return; }
        if (!response.ok && response.status !== 409) throw new Error('retry');
        polls = 0;
      } catch (error) {
        if (!stopped && error.name !== 'AbortError') {
          reset('质检暂时无法重试，已生成图片不受影响。');
          button('刷新质检状态', refresh);
        }
        return;
      } finally {
        busy = false;
        item.disabled = false;
      }
      if (!stopped) refresh();
    }

    async function refresh() {
      if (stopped || busy) return;
      if (timer !== null) window.clearTimeout(timer);
      timer = null;
      busy = true;
      controller = new AbortController();
      try {
        const response = await fetch(endpoint, {signal: controller.signal, cache: 'no-store'});
        const data = await response.json();
        if (stopped) return;
        if (response.status === 401) { window.location.href = '/login'; return; }
        if (response.status === 404) { reset('历史记录不存在或正在删除。'); return; }
        if (!response.ok || !data.success) throw new Error('read');
        const row = data.inspection;
        if (row && row.generation_id !== generationId) throw new Error('identity');
        reset('');
        if (!row) {
          reset(data.pending_discovery ? '图片已生成，正在安排质检。' : '这条记录尚无质检报告。');
        } else if (row.inspection_status === 'COMPLETED' && row.report) {
          renderReport(panel, row.report, generationId);
        } else if (row.inspection_status === 'ERROR') {
          reset('质检未完成，不能据此判定图片不合格。已生成图片可正常使用。');
          if (['CALL_OUTCOME_UNKNOWN', 'PROVIDER_TIMEOUT'].includes(row.error_code)) {
            panel.appendChild(node('p', '上次请求可能已产生模型费用；重试前请确认。', 'inspection-note'));
          }
          if (row.can_retry) {
            const item = button('重试质检', () => retry(row, item));
          }
        } else {
          reset(data.enabled ? (row.inspection_status === 'RUNNING' ? '图片已生成，质检进行中。' : '图片已生成，质检排队中。') : '质检暂未运行，已生成图片可正常使用。');
        }
        button('刷新质检状态', () => { polls = 0; refresh(); });
        if (data.enabled && (data.pending_discovery || (row && ['PENDING', 'RUNNING'].includes(row.inspection_status)))) {
          if (++polls < 120) timer = window.setTimeout(refresh, 5000);
          else panel.appendChild(node('p', '质检仍在后台处理，可以稍后刷新。'));
        }
      } catch (error) {
        if (!stopped && error.name !== 'AbortError') {
          reset('质检报告暂时无法加载，已生成图片不受影响。');
          button('刷新质检状态', refresh);
        }
      } finally {
        busy = false;
      }
    }

    reset('正在读取质检状态…');
    refresh();
    return () => {
      stopped = true;
      if (timer !== null) window.clearTimeout(timer);
      controller?.abort();
    };
  }

  window.PhotographyInspection = {mount};
})();
