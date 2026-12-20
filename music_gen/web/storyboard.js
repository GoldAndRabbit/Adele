(() => {
  const board = document.getElementById('videoBoard');
  const content = document.getElementById('boardContent');
  const charactersPanel = document.getElementById('characterPanel');
  let loaded = false;

  function element(tag, text) {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  }

  function promptButton(prompt, label = '生图 Prompt') {
    const details = document.createElement('details');
    details.className = 'image-prompt';
    const field = document.createElement('textarea');
    field.readOnly = true;
    field.setAttribute('aria-label', '完整生图提示词');
    field.value = prompt;
    const copy = element('button', '复制提示词');
    copy.type = 'button';
    copy.onclick = async () => {
      try {
        await navigator.clipboard.writeText(prompt);
        copy.textContent = '已复制';
      } catch {
        field.focus();
        field.select();
        copy.textContent = '已选中，可手动复制';
      }
    };
    details.append(element('summary', label), field, copy);
    return details;
  }

  function preview(source, title) {
    const link = document.createElement('a');
    link.href = source;
    link.target = '_blank';
    link.rel = 'noopener';
    const image = document.createElement('img');
    image.src = source;
    image.alt = title;
    link.append(image);
    return link;
  }

  async function openBoard() {
    if (loaded) return;
    loaded = true;
    try {
      const response = await fetch('storyboard.json');
      if (!response.ok) throw new Error();
      const plan = await response.json();
      const cards = document.createElement('div');
      cards.className = 'shot-grid';
      const cast = document.createDocumentFragment();
      const characters = Object.entries(plan.characters);
      for (const [name, description] of characters) {
        const reference = [plan.style, name + '：' + description,
          '单人定妆参考图，同一人同一套衣服，左半为正面半身，右半为四分之三侧面全身。素灰背景，柔和日光，无文字。'].join('\n');
        const card = document.createElement('article');
        card.append(element('h3', name));
        const source = plan.characterImages?.[name];
        const looks = plan.looks?.[name];
        if (looks) {
          const gallery = element('div', '');
          gallery.className = 'look-grid';
          for (const look of looks) {
            const figure = document.createElement('figure');
            figure.append(preview(look.image, look.title), element('figcaption', look.title));
            if (look.prompt) figure.append(promptButton(look.prompt));
            gallery.append(figure);
          }
          card.append(gallery);
        } else if (source) {
          card.append(preview(source, name + '的定妆参考图'));
        }
        card.append(element('p', description), promptButton(reference));
        cast.append(card);
      }
      const scenePanel = document.getElementById('scenePanel');
      const scenes = (plan.scenes || []).map(scene => {
        const card = document.createElement('article');
        card.append(element('h3', scene.title), preview(scene.image, scene.title), promptButton(scene.prompt));
        return card;
      });
      scenePanel.replaceChildren(...scenes);
      for (const {title, prompt, transition, cast: names, image} of plan.shots) {
        const card = document.createElement('article');
        const slot = image ? preview(image, title) : element('div', '待出图');
        slot.className = 'shot-image';
        card.append(element('h3', title), slot, element('p', prompt), element('small', transition),
          promptButton([plan.style, ...names.map(name => name + '：' + plan.characters[name]), prompt].join('\n')));
        cards.append(card);
      }
      charactersPanel.replaceChildren(cast);
      content.replaceChildren(element('small', '歌词版本 ' + plan.version), element('p', '首轮建议 ' + (characters.length + plan.shots.length) + ' 张：' + characters.length + ' 张人物定妆图，' + plan.shots.length + ' 张关键帧。'),
        promptButton(plan.style, '整体画风 Prompt · Rinarino 国漫 × 日系厚涂'), cards);
    } catch {
      charactersPanel.textContent = '人物设定暂未载入，可切换标签后重试。';
      loaded = false;
      content.textContent = '分镜方案暂未载入，可切换标签后重试。';
    }
  }

  board.addEventListener('showboard', openBoard);
  if (!board.hidden || !charactersPanel.hidden) openBoard();
})();
