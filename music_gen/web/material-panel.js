(() => {
  const panel = document.getElementById('materialPanel');
  const cards = document.getElementById('mpCards');
  const status = document.getElementById('mpStatus');
  let state = 'idle';

  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text ?? '';
    return node;
  }

  function materialCard(material) {
    const card = element('article');
    card.append(element('h3', material.title), element('p', material.fact));

    const detail = element('details');
    detail.append(element('summary', '展开创作延展'));
    detail.addEventListener('toggle', () => {
      detail.firstElementChild.textContent = detail.open ? '收起创作延展' : '展开创作延展';
    });
    for (const paragraph of (material.long_text || material.image || '').split(/\n{2,}/)) {
      if (paragraph.trim()) detail.append(element('p', paragraph.trim()));
    }
    if (/^https?:\/\//i.test(material.url)) {
      const source = element('a', '资料来源 ↗');
      source.href = material.url;
      source.target = '_blank';
      source.rel = 'noreferrer';
      detail.append(source);
    }
    card.append(detail);
    return card;
  }

  panel.addEventListener('showmaterials', async () => {
    if (state !== 'idle') return;
    state = 'loading';
    status.textContent = '正在加载城市素材…';
    status.hidden = false;
    try {
      const response = await fetch('materials-data.json');
      if (!response.ok) throw new Error('Materials unavailable');
      const materials = await response.json();
      cards.replaceChildren(...materials.map(materialCard));
      state = 'loaded';
      status.hidden = materials.length > 0;
      if (!materials.length) status.textContent = '暂无城市素材。';
    } catch {
      state = 'idle';
      status.textContent = '素材加载失败，请重新打开「素材」重试。';
    }
  });
})();
