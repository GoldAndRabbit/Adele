(()=>{
const $=id=>document.getElementById(id), make=(tag,cls,text)=>{const n=document.createElement(tag);n.className=cls||'';if(text)n.textContent=text;return n};
const root=$('songView');root.innerHTML=`<div class="studio-grid"><section class="song-nav studio-pane" aria-label="歌曲"><div class="pane-label">歌曲</div><div id="songList"></div></section><section class="version-nav studio-pane"><div class="pane-label">版本 <span id="versionCount"></span></div><div id="versionList"></div></section><section class="control-pane studio-pane"><div class="now-heading"><span class="overline">歌曲创作 / 本地试听</span><h1 id="nowVersion"></h1><button type="button" class="copy-btn" id="copyVersionName" disabled>复制歌名和版本号</button><a id="sunoListen" hidden target="_blank" rel="noopener noreferrer">在 Suno 试听</a><a id="audioDownload" download hidden>下载音频</a></div><audio id="studioAudio" preload="auto"></audio><div class="transport"><button id="backTen" aria-label="后退10秒">−10s</button><button id="playSong" aria-label="播放" class="primary-play">▶ 播放</button><button id="forwardTen" aria-label="前进10秒">+10s</button><select id="playRate" aria-label="播放速度"><option value="0.8">0.8×</option><option value="1" selected>1×</option><option value="1.2">1.2×</option></select></div><input id="seekSong" type="range" min="0" max="100" step="0.1" value="0" aria-label="播放进度"><div class="time-line"><span id="elapsed">0:00</span><span id="audioState" role="status"></span><span id="total">—</span></div><section id="videoPreview" aria-label="字幕预览" hidden><h2>字幕预览 <small id="previewRecording"></small></h2><video controls playsinline preload="metadata" aria-label="歌曲字幕视频"></video></section><div id="draftHint"></div></section><section class="writing-notes studio-pane"><div class="notes-heading"><h2>歌词设计</h2><span id="designVersion"></span><button id="editLyrics" type="button" aria-controls="editText" aria-expanded="false" disabled>开启人工编辑</button><button id="previewSubmission" type="button" aria-pressed="false" disabled>预览提交歌词</button><button id="saveEdit" type="button" hidden disabled>保存编辑版本</button><button id="cancelEdit" type="button" hidden>取消编辑</button><button id="sunoConnect" type="button">连接 Suno</button><button id="submitMusic" type="button" disabled>提交 Suno 音乐创作</button></div><p id="submitMusicStatus" role="status" hidden></p><button id="unlockMusic" type="button" hidden>解锁试听</button><div id="editText" hidden><textarea id="editLeft" aria-label="编辑左列歌词"></textarea><textarea id="editRight" aria-label="编辑右列歌词"></textarea></div><div id="rhymeNotes"></div><section id="storyOutline" hidden><h2>整体结构设计</h2><p></p></section></section><section class="creation-pane studio-pane"><div class="creation-tabs" role="tablist" aria-label="创作内容">
<button id="boardTab" role="tab" aria-controls="videoBoard">视频分镜</button>
<button id="clipsTab" role="tab" aria-controls="clipsPanel">视频片段</button>
<button id="charactersTab" role="tab" aria-controls="characterPanel">人物设定</button>
<button id="scenesTab" role="tab" aria-controls="scenePanel">场景设定</button>
<button id="styleTab" role="tab" aria-controls="generationArea">风格创作</button>
<button id="storyTab" role="tab" aria-controls="storyView">故事底稿</button>
<button id="materialsTab" role="tab" aria-controls="materialPanel">素材</button></div><section id="generationArea"></section><section id="clipsPanel" hidden></section><section id="scenePanel" hidden></section><section id="characterPanel" hidden></section><section id="videoBoard" hidden><div id="boardContent"></div></section></section></div>`;
$('generationArea').before($('materialPanel'));
$('generationArea').after($('storyView'));
const creationTabs = [...root.querySelectorAll('.creation-tabs button')];
async function showVideoClips() {
  const panel = $('clipsPanel');
  try {
    const response = await fetch('api/video-clips', {cache:'no-store'});
    if (!response.ok) throw new Error();
    const groups = await response.json();
    const content = document.createDocumentFragment();
    for (const group of groups) {
      const heading = document.createElement('h3');
      heading.textContent = group.version + ' · ' + group.clips.length + ' 个片段';
      const grid = document.createElement('div');
      grid.className = 'clip-gallery';
      for (const clip of group.clips) {
        const figure = document.createElement('figure');
        const caption = document.createElement('figcaption');
        caption.textContent = clip.title;
        const player = document.createElement('video');
        player.controls = true;
        player.playsInline = true;
        player.preload = 'none';
        player.poster = clip.poster;
        player.src = clip.src;
        player.setAttribute('aria-label', clip.title);
        player.onplay = () => {
          for (const media of root.querySelectorAll('audio, video')) {
            if (media !== player) media.pause();
          }
        };
        figure.append(player, caption);
        grid.append(figure);
      }
      content.append(heading, grid);
    }
    panel.replaceChildren(groups.length ? content : '还没有生成的视频片段。');
  } catch {
    panel.textContent = '视频片段加载失败，请重新打开这个标签。';
  }
}
function showCreationTab(selected) {
  for (const tab of creationTabs) {
    const panel = $(tab.getAttribute('aria-controls'));
    panel.setAttribute('role', 'tabpanel');
    panel.setAttribute('aria-labelledby', tab.id);
    panel.hidden = tab !== selected;
    tab.setAttribute('aria-selected', String(tab === selected));
    tab.tabIndex = tab === selected ? 0 : -1;
  }
  if (selected.id === 'clipsTab') showVideoClips();
  else $('clipsPanel').querySelectorAll('video').forEach(player => player.pause());
  if (selected.id === 'materialsTab') $('materialPanel').dispatchEvent(new Event('showmaterials'));
  if (['boardTab', 'charactersTab', 'scenesTab'].includes(selected.id)) $('videoBoard').dispatchEvent(new Event('showboard'));
  if (selected.id === 'storyTab') $('storyView').dispatchEvent(new Event('showstory'));
}
creationTabs.forEach((tab, index) => {
  tab.onclick = () => showCreationTab(tab);
  tab.onkeydown = event => {
    const size = creationTabs.length;
    const next = {ArrowRight:(index+1)%size, ArrowLeft:(index+size-1)%size, Home:0, End:size-1}[event.key];
    if (next === undefined) return;
    event.preventDefault();
    creationTabs[next].click();
    creationTabs[next].focus();
  };
});
showCreationTab($('boardTab'));
let library=[],song=null,version=null;
const editPrefix = SONG.storage + '-lyric-edits:';
// 人工编辑的歌词稿存到后端 lyric-edits.json；旧版存在 localStorage 的稿子载入时自动迁移。
async function uploadLyricEdit(edit) {
  const response = await fetch('api/lyric-edits', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(edit)});
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || ('HTTP ' + response.status));
}
// 版本号 yymmddhhmmss（北京时间），一分钟内多次保存也不重号。
function versionStamp(date) {
  const parts = new Intl.DateTimeFormat('en-GB', {timeZone:'Asia/Shanghai', year:'2-digit',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(date);
  const fields = Object.fromEntries(parts.map(part => [part.type,part.value]));
  return ['year','month','day','hour','minute','second'].map(key => fields[key]).join('');
}
const unsavedLyrics = new Map();
const lyricInputs = [$('editLeft'), $('editRight')];
const editedLyrics = () => {
  const [left, right] = lyricInputs.map(input => input.value);
  return left && right ? left + '\n' + right : left || right;
};
function originalLyricsVersion(start = version, includeDraftBases = false) {
  let original = start;
  const visited = new Set([start.id]);
  while (!original.src) {
    const parentId = original.parent;
    const baseStamp = includeDraftBases && original.base_version;
    const parent = parentId
      ? song.versions.find(candidate => candidate.id === parentId)
        || song.versions.find(candidate => candidate.draft === parentId)
      : song.versions.find(candidate => baseStamp && candidate.version_stamp === baseStamp);
    if (!parent) break;
    if (visited.has(parent.id)) return start;
    visited.add(parent.id);
    original = parent;
  }
  return original;
}

function showLyricEditor(editing) {
  $('editText').hidden = !editing;
  $('rhymeNotes').hidden = editing;
  $('editLyrics').disabled = editing;
  $('editLyrics').setAttribute('aria-expanded', String(editing));
  $('previewSubmission').disabled = editing || !version.lyrics.trim();
  $('saveEdit').hidden = !editing;
  $('cancelEdit').hidden = !editing;
  $('submitMusic').disabled = musicJobActive || editing || !version.lyrics.trim();
}

$('editLyrics').onclick = () => {
  const draft = unsavedLyrics.get(version.id);
  const lyricLines = version.lyrics.split('\n');
  const middle = Math.ceil(lyricLines.length / 2);
  const columns = draft ?? [lyricLines.slice(0,middle).join('\n'), lyricLines.slice(middle).join('\n')];
  lyricInputs.forEach((input, index) => { input.value = columns[index]; });
  showLyricEditor(true);
  checkLyricChanges();
  lyricInputs[0].focus();
};
function checkLyricChanges() {
  const text = editedLyrics().trim();
  $('saveEdit').disabled = !text || text === version.lyrics.trim();
}
for (const input of lyricInputs) input.oninput = () => {
  unsavedLyrics.set(version.id, lyricInputs.map(input => input.value));
  checkLyricChanges();
};
// 预览与提交走后端同一份清理规则：去掉押韵/拼音批注，只留纯歌词和段落标签。
async function submissionLyrics(lyrics) {
  return (await api('api/suno/lyrics-preview', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({lyrics})})).lyrics;
}
function showSubmissionPreview(text) {
  const button = $('previewSubmission');
  button.setAttribute('aria-pressed', String(text !== null));
  button.textContent = text === null ? '预览提交歌词' : '返回歌词设计';
  if (text === null) return showWritingNotes(version);
  $('rhymeNotes').replaceChildren(make('pre', 'submission-preview', text));
}
$('previewSubmission').onclick = async () => {
  if ($('previewSubmission').getAttribute('aria-pressed') === 'true') return showSubmissionPreview(null);
  try {
    showSubmissionPreview(await submissionLyrics(version.lyrics));
  } catch (error) {
    showMusicStatus('预览失败：' + error.message);
  }
};
$('cancelEdit').onclick = () => {
  unsavedLyrics.delete(version.id);
  showLyricEditor(false);
  $('editLyrics').focus();
};
$('saveEdit').onclick = async () => {
  const now = new Date();
  const stamp = versionStamp(now);
  const id = 'edit-' + crypto.randomUUID();
  const edit = {id, version_stamp:stamp, created:now.getTime(), label:'人工编辑', parent:version.id,
    lyrics:editedLyrics().trim(), generation:{...version.generation}, story_outline:version.story_outline};
  delete edit.generation.lyrics;
  try {
    await uploadLyricEdit({name:song.name, version:edit});
  } catch (error) {
    alert('保存失败：' + error.message);
    return;
  }
  unsavedLyrics.delete(version.id);
  song.versions.unshift(edit);
  pickSong(song, edit);
};
const jobKey = SONG.storage + '-active-suno-job';
let musicJobActive = false;
// 生成完但等授权下载额度时，提示要一直留着，切换版本也不隐藏。
let musicJobNeedsAction = false;

async function api(path, options) {
  const response = await fetch(path, {...options, cache:'no-store'});
  const data = await response.json();
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : '提交内容不符合 Suno 的要求。');
    error.status = response.status;
    throw error;
  }
  return data;
}

async function refreshSunoStatus() {
  const button = $('sunoConnect');
  try {
    const {authorized} = await api('/api/suno/status');
    button.textContent = authorized ? 'Suno 已授权' : '连接 Suno';
    button.dataset.authorized = String(authorized);
  } catch {
    button.textContent = '检查 Suno 授权';
  }
}
$('sunoConnect').onclick = () => {
  if ($('sunoConnect').dataset.authorized === 'true') refreshSunoStatus();
  else {
    window.open('suno-connect.html', '_blank', 'noopener,noreferrer');
    const check = setInterval(async () => {
      await refreshSunoStatus();
      if ($('sunoConnect').dataset.authorized === 'true') clearInterval(check);
    }, 2500);
    setTimeout(() => clearInterval(check), 600000);
  }
};
window.addEventListener('focus', refreshSunoStatus);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refreshSunoStatus();
});
refreshSunoStatus();

function showMusicStatus(message, percent) {
  const status = $('submitMusicStatus');
  status.hidden = false;
  if (percent === undefined) {
    status.textContent = message;
    return;
  }
  const bar = make('progress', 'music-progress');
  bar.max = 100;
  bar.value = percent;
  status.replaceChildren(bar, make('span', '', message));
}
// 后端按 Suno 返回的录音状态给出阶段进度；生成中 Suno 可能一次等很久才回状态，
// 这段时间按已用时间（一般约 3 分钟）缓慢推进，最多到 80%，等真实状态更新。
function musicProgress(job) {
  const {percent = 5, stage = '正在向 Suno 提交创作'} = job.progress || {};
  const elapsed = job.created ? Math.max(0, (Date.now() - job.created) / 1000) : 0;
  const estimate = job.status === 'generating' ? Math.min(80, 15 + elapsed / 180 * 65) : 0;
  const shown = Math.round(Math.max(percent, estimate));
  return [stage + ' · ' + shown + '% · 已用 ' + fmt(elapsed), shown];
}
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));

async function followMusicJob(id) {
  musicJobActive = true;
  $('submitMusic').disabled = true;
  try {
    while (true) {
      const job = await api('api/suno/jobs/' + id);
      if (job.status === 'error') {
        save(jobKey, '');
        throw new Error('❌ ' + job.message);
      }
      if (job.status === 'needs_download') {
        const unlock = $('unlockMusic');
        musicJobNeedsAction = true;
        showMusicStatus('✅ Suno 已生成完成。接入本地播放器需使用 ' + job.download_count + ' 个下载额度，点下方按钮确认。', 90);
        unlock.textContent = '同意使用额度并接入';
        unlock.hidden = false;
        unlock.disabled = false;
        unlock.onclick = async () => {
          unlock.disabled = true;
          musicJobNeedsAction = false;
          try {
            await api('api/suno/jobs/' + id + '/unlock', {method:'POST'});
            unlock.hidden = true;
            await followMusicJob(id);
          } catch (error) {
            showMusicStatus(error.message);
            unlock.disabled = false;
          }
        };
        return;
      }
      if (job.status === 'complete') {
        const [first] = job.recordings;
        const target = library.find(item => item.name === first.title.split(' · ')[0]);
        if (target) {
          const seen = new Set(target.versions.map(item => item.id));
          for (const track of job.recordings) {
            if (!seen.has(track.url)) target.versions.push(recordingVersion(track));
          }
          target.versions.sort(compareVersions);
          if (target === song && $('editText').hidden) pickSong(target, target.versions.find(item => item.id === first.url));
        }
        save(jobKey, '');
        showMusicStatus(job.recordings.length === job.total
          ? '✅ 生成完成。选择版本即可试听。'
          : '生成完成，已加入可试听的录音。', 100);
        return;
      }
      showMusicStatus(...musicProgress(job));
      await wait(3500);
    }
  } catch (error) {
    if (error.status === 404) save(jobKey, '');
    showMusicStatus(error.message);
  } finally {
    musicJobActive = false;
    $('submitMusic').disabled = !$('editText').hidden || !version?.lyrics.trim();
  }
}

$('submitMusic').onclick = async () => {
  const {generation = {}, lyrics, story_outline} = version;
  const prompt = generation.prompt;
  if (!prompt?.trim()) {
    showMusicStatus('当前版本还没有英文风格提示词。');
    return;
  }
  const existing = read(jobKey);
  if (existing) return followMusicJob(existing);
  const id = crypto.randomUUID();
  $('submitMusic').disabled = true;
  musicJobActive = true;
  showMusicStatus('正在向 Suno 提交创作…');
  save(jobKey, id);
  try {
    await api('api/suno/jobs', {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({id,song:song.name,version:$('nowVersion').textContent,lyrics,prompt,
        prompt_zh:generation.prompt_zh || '', model:generation.model || null, outline:story_outline || []})});
  } catch (error) {
    if (error.status && error.status < 500) save(jobKey, '');
    showMusicStatus(error.message);
    if (error.status === 401) refreshSunoStatus();
    musicJobActive = false;
    $('submitMusic').disabled = !$('editText').hidden || !version?.lyrics.trim();
    return;
  }
  await followMusicJob(id);
};

const audio=$('studioAudio'),fmt=t=>Number.isFinite(t)?Math.floor(t/60)+':'+String(Math.floor(t%60)).padStart(2,'0'):'—';
const copyVersionName = $('copyVersionName');
copyVersionName.onclick = async () => {
  const name = [song.name, $('nowVersion').textContent].join(' ');
  try {
    await navigator.clipboard.writeText(name);
    copyVersionName.textContent = '已复制';
  } catch {
    window.prompt('请复制歌名和版本号', name);
  }
};
window.addEventListener('message', event => {
  if (event.source === window.parent && event.origin === 'http://127.0.0.1:8160'
      && event.data === 'pause-music-preview') audio.pause();
});
const read=k=>{try{return localStorage.getItem(k)}catch{return null}},save=(k,v)=>{try{localStorage.setItem(k,v)}catch{}};
const chinesePromptSections = [
  ['基本设定', /^(?:创作一首|普通话|参考)|(?:BPM|每分钟|时长|^目标四分钟)/i],
  ['人声与唱法', /^(?:男声|由一位|按语意|遇到长句|按所附歌词|逐行|主唱)|咬字/],
  ['前奏', /^(?:首句之前|前奏)|短前奏/],
  ['主歌', /^主歌|稀疏的木吉他/],
  ['预副歌', /^预副歌/],
  ['副歌', /^(?:第一次副歌|副歌)|^唱到“太原/],
  ['器乐间奏', /^器乐间奏/],
  ['桥段', /^桥段|^唱到.*桥段/],
  ['末段副歌', /^(?:末段|最后一次副歌|最后全乐队)/],
  ['尾奏', /^(?:尾奏|结尾)|以完整、轻柔的尾奏/],
  ['情绪与动态', /^(?:强弱|情绪)/],
  ['排除风格', /^避免/],
];

function chinesePromptDetails(prompt) {
  const details = make('details', 'prompt-detail');
  details.open = true;
  const list = make('dl', 'chinese-prompt-sections');
  const sections = new Map();
  const sentences = prompt.replace(/，(?=第一次副歌)/g, '。')
    .split(/(?<=[。！？；])|\n+/).map(text => text.trim()).filter(Boolean);
  for (const sentence of sentences) {
    const heading = chinesePromptSections.find(([, pattern]) => pattern.test(sentence))?.[0] || '补充要求';
    if (!sections.has(heading)) sections.set(heading, []);
    sections.get(heading).push(sentence);
  }
  for (const heading of [...chinesePromptSections.map(([name]) => name), '补充要求']) {
    const sentences = sections.get(heading);
    if (!sentences) continue;
    const body = make('dd');
    body.append(...sentences.map(sentence => make('p', '', sentence)));
    list.append(make('dt', '', heading), body);
  }
  details.append(make('summary', '', '中文风格提示词（参考）'), list);
  return details;
}

function paramPanel(g){const box=make('div','parameter-box');box.append(make('h2','','生成参数'));if(!g){box.append(make('p','muted','歌词候选稿，尚未生成音频。'));return box}
const pairs=[['模型',g.model],['模式',g.mode],['目标时长',g.requestedDuration],['人声',g.vocalGender],['Weirdness（实验程度）',g.weirdness+'%'],['Style Influence（风格影响程度）',g.styleInfluence+'%'],['Variety（多样性）',g.variety],['Max Mode（最高质量模式）',g.maxMode],['Personalize（个性化）',g.personalize],['参考音频',g.referenceAudio],['排除风格',g.excludeStyles||'无']];const dl=make('dl','params-grid');for(const [k,v]of pairs)dl.append(make('dt','',k),make('dd','',v??'未记录'));if(g.model){const settings=make('details','prompt-detail');settings.append(make('summary','','录音参数'),dl);box.append(settings)}
const prompts = make('div', 'prompt-columns');
box.append(prompts);
const detail = make('details', 'prompt-detail');
detail.open = true;
const text = make('textarea', 'prompt-content');
text.value = g.prompt || '';
text.readOnly = true;
text.rows = 10;
text.setAttribute('aria-label', 'Style Prompt');
const copy = make('button', 'copy-btn', '复制Style Prompt');
copy.onclick = async () => {
  try {
    await navigator.clipboard.writeText(text.value);
    copy.textContent = '已复制';
  } catch {
    text.focus();
    text.select();
    copy.textContent = '已选中，请复制';
  }
};
detail.append(make('summary', '', 'Style Prompt'), text, copy);
prompts.append(detail);
if (g.prompt_zh) prompts.append(chinesePromptDetails(g.prompt_zh));
return box}
function versionButton(v) {
  const button = make('button', 'nav-entry');
  button.dataset.version = v.id;
  button.title = v.label;
  button.append(make('strong', '', v.displayVersion || v.version_stamp || v.label));
  button.onclick = () => pickVersion(v);
  return button;
}

function pickSong(s, selected) {
  song = s;
  document.querySelectorAll('#songList button').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.song === s.name));
  });
  $('versionCount').textContent = s.versions.length;
  const list = $('versionList');
  list.replaceChildren();
  const mainVersions = [];
  const lyricEdits = new Map();
  for (const v of s.versions) {
    const original = originalLyricsVersion(v, true);
    if (original === v) {
      mainVersions.push(v);
    } else {
      if (!lyricEdits.has(original.id)) lyricEdits.set(original.id, []);
      lyricEdits.get(original.id).push(v);
    }
  }
  for (const v of mainVersions) {
    list.append(versionButton(v));
    const edits = lyricEdits.get(v.id);
    if (!edits) continue;
    const sublist = make('div', 'lyric-version-list');
    sublist.setAttribute('role', 'group');
    sublist.setAttribute('aria-label', (v.displayVersion || v.version_stamp || v.label) + ' 的歌词稿');
    sublist.append(...edits.map(versionButton));
    list.append(sublist);
  }
  pickVersion(selected || mainVersions[0] || s.versions[0]);
}

// 还原零声母拼写与缩写，使相同韵母共用标签和颜色。
function rhymeFinal(pinyin) {
  const sound = pinyin.toLowerCase().normalize('NFD').replace(/u\u0308/g, 'ü')
    .replace(/[\u0300-\u036f]/g, '');
  if (sound.startsWith('y')) {
    const tail = sound.slice(1);
    if (tail.startsWith('u')) return 'ü' + tail.slice(1);
    return tail.startsWith('i') ? tail : 'i' + tail;
  }
  if (sound.startsWith('w')) {
    const tail = sound.slice(1);
    return tail === 'u' ? tail : 'u' + tail;
  }
  const final = sound.replace(/^([jqx])u/, '$1ü').replace(/^(?:zh|ch|sh|[bpmfdtnlgkhjqxrzcs])/, '');
  return ({iu:'iou', ui:'uei', un:'uen'})[final] || final;
}
const rhymeFinals = 'a ang eng iang uang an en ai ei ao ou e o i u ü er ia ie iao iou ian in ing iong ua uo uai uei uan uen ueng ong üe üan ün'.split(' ');
function rhymeColor(final) {
  const index = rhymeFinals.indexOf(final);
  return index < 0 ? '#626859' : `hsl(${(index * 137 + 255) % 360} 58% 33%)`;
}
function sectionColorKey(label) {
  return label.trim().toLowerCase().replace(/\s+\d+$/, '').replace(/\s+/g, '-');
}

function showWritingNotes(v) {
  const outline = $('storyOutline');
  outline.hidden = !v.story_outline?.length;
  outline.querySelector('p').textContent = (v.story_outline || []).join(' => ');
  const key = SONG.storage + '-imagery-' + v.id;
  const choices = SONG.lyric_images || [];
  const saved = JSON.parse(read(key) || 'null');
  const defaults = choices.filter(word => v.lyrics.includes(word));
  const selected = new Set(Array.isArray(saved)
    ? [...saved, ...defaults.filter(word => SONG.imagery_added_since_legacy?.includes(word))]
    : [...defaults.filter(word => !saved?.excluded?.includes(word)), ...(saved?.included || [])]);
  const lines = v.lyrics.split('\n');
  const words = [...selected].filter(Boolean).sort((a,b) => b.length-a.length);
  const notes = document.createDocumentFragment();
  for (const line of lines) {
    const row = make('div', 'annotated-line');
    const heading = /^\s*\[([^\]]+)\]\s*$/.exec(line);
    if (heading) {
      row.dataset.songSection = sectionColorKey(heading[1]);
      row.textContent = line;
    } else if (!line.trim()) {
      row.textContent = line;
    } else {
      let start = 0;
      for (let i = 0; i < line.length;) {
        const word = words.find(term => line.startsWith(term, i));
        if (!word) { i++; continue; }
        row.append(line.slice(start, i), make('strong', 'lyric-image', word));
        i += word.length;
        start = i;
      }
      row.append(line.slice(start));
      const end = line.match(/[\p{Script=Han}](?=[^\p{Script=Han}]*$)/u)?.[0];
      const pinyin = SONG.rhyme_readings?.[line.trim()] || SONG.rhyme_pinyin?.[end];
      if (pinyin) {
        const final = rhymeFinal(pinyin);
        const mark = make('small', 'rhyme-mark', '（' + final + '）');
        mark.style.color = rhymeColor(final);
        row.append(mark);
      }

    }
    notes.append(row);
  }
  const columns = make('div', 'annotated-columns');
  columns.append(notes);
  $('rhymeNotes').replaceChildren(columns);
}
function recordingVersion(track, outline) {
  return {...track,id:track.url,label:track.title.split(' · ').slice(1).join(' · '),
    story_outline:track.story_outline || outline,lyrics:track.generation?.lyrics || '',
    displayVersion:track.batch_suffix ? track.version_stamp + ' ' + track.batch_suffix : undefined};
}
const compareVersions = (a,b) => (b.version_stamp || '').localeCompare(a.version_stamp || '')
  || (b.created || 0) - (a.created || 0);
const previewPanel = $('videoPreview');
const previewPlayer = previewPanel.querySelector('video');
previewPlayer.addEventListener('play', () => audio.pause());
audio.addEventListener('play', () => previewPlayer.pause());
function pickVersion(v) {
  const preview = v.video_preview ? v : song.versions.find(item => item.video_preview);
  previewPlayer.pause();
  previewPanel.hidden = !preview;
  $('previewRecording').textContent = preview?.displayVersion || preview?.version_stamp || '';
  if (previewPlayer.getAttribute('src') !== (preview?.video_preview || null)) {
    if (preview) previewPlayer.src = preview.video_preview;
    else previewPlayer.removeAttribute('src');
    previewPlayer.load();
  }
  version = v;
  $('previewSubmission').setAttribute('aria-pressed', 'false');
  $('previewSubmission').textContent = '预览提交歌词';
  if (!musicJobActive && !musicJobNeedsAction) $('submitMusicStatus').hidden = true;
  showLyricEditor(false);
  const name = v.displayVersion || v.version_stamp || v.label;
  $('designVersion').textContent = '当前版本 ' + name;
  $('nowVersion').textContent = name;
  showWritingNotes(v);
  copyVersionName.disabled = false;
  copyVersionName.textContent = '复制歌名和版本号';
  document.querySelectorAll('#versionList button').forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.version === v.id));
  });
  $('generationArea').replaceChildren(paramPanel(v.generation));
  const listenUrl = /^https:\/\/suno\.com\/song\/[0-9a-f-]+$/i.test(v.url || '') ? v.url : '';
  $('sunoListen').hidden = !listenUrl;
  $('sunoListen').href = listenUrl;
  $('draftHint').textContent = v.src || listenUrl ? '' : '歌词草稿，尚无音频。';

  audio.pause();
  if (v.src) audio.src = v.src;
  else audio.removeAttribute('src');
  audio.load();
  audio.playbackRate = Number($('playRate').value);
  for (const id of ['playSong', 'seekSong', 'backTen', 'forwardTen']) $(id).disabled = !v.src;
  $('audioDownload').hidden = !v.src;
  $('audioDownload').href = v.src || '';
  $('audioState').textContent = v.src ? '载入音频…' : (listenUrl ? '可在 Suno 试听' : '歌词草稿');
  $('total').textContent = '—';
  $('elapsed').textContent = '0:00';
  $('seekSong').value = 0;
  save(SONG.storage + '-selected-version', v.id);
}

function updatePlayback() {
  $('elapsed').textContent = fmt(audio.currentTime);
  $('seekSong').value = audio.currentTime || 0;
}

audio.onloadedmetadata = () => {
  $('total').textContent = fmt(Math.round(audio.duration));
  $('seekSong').max = audio.duration;
  $('audioState').textContent = version.src.startsWith('api/') ? 'Suno 音频' : '本地音频';
  updatePlayback();
};
audio.ontimeupdate = updatePlayback;
audio.onplay = () => {
  $('playSong').textContent = 'Ⅱ 暂停';
  $('playSong').setAttribute('aria-label', '暂停');
};
audio.onpause = () => {
  $('playSong').textContent = '▶ 播放';
  $('playSong').setAttribute('aria-label', '播放');
};
audio.onended = () => {
  $('audioState').textContent = '播放结束';
  updatePlayback();
};
audio.onerror = () => {
  if (version?.src) $('audioState').textContent = '音频读取失败，请重试';
};
$('playSong').onclick = async () => {
  if (audio.paused) {
    try { await audio.play(); } catch { $('audioState').textContent = '播放失败，请重试'; }
  } else {
    audio.pause();
  }
};
$('seekSong').oninput = () => {
  audio.currentTime = Number($('seekSong').value);
  updatePlayback();
};
$('backTen').onclick = () => {
  audio.currentTime = Math.max(0, audio.currentTime - 10);
  updatePlayback();
};
$('forwardTen').onclick = () => {
  if (!Number.isFinite(audio.duration)) return;
  audio.currentTime = Math.min(audio.duration, audio.currentTime + 10);
  updatePlayback();
};
$('playRate').onchange = () => { audio.playbackRate = Number($('playRate').value); };

Promise.all([fetch('recordings.json',{cache:'no-store'}).then(r=>r.json()),fetch('songs.json',{cache:'no-store'}).then(r=>r.json()),fetch('lyric-edits.json',{cache:'no-store'}).then(r=>r.ok?r.json():[])]).then(async([tracks,drafts,savedEdits])=>{const outlines=new Map(drafts.map(d=>[d.id,d.story_outline]));const used=new Set();function add(name,v){if(SONG.hidden_songs?.includes(name))return;let s=library.find(x=>x.name===name);if(!s){s={name,versions:[]};library.push(s)}s.versions.push(v)}for(const t of tracks){const name=t.title.split(' · ')[0];add(name,recordingVersion(t,outlines.get(t.draft)));if(t.draft)used.add(t.draft)}for(const d of drafts){if(used.has(d.id))continue;const parts=d.title.split('·');const name=parts[parts.length-1];add(name,{id:d.id,base_version:d.base_version,story_outline:d.story_outline,version_stamp:d.version_stamp,label:d.label||parts.find(p=>p.startsWith('版本'))+' · 歌词稿',lyrics:d.lyrics,generation:d.generation && {...d.generation,lyrics:d.lyrics}})}const savedIds = new Set(savedEdits.map(edit => edit.version.id));
  for (const edit of savedEdits) add(edit.name, edit.version);
  let localKeys = [];
  try { localKeys = Object.keys(localStorage).filter(key => key.startsWith(editPrefix)); } catch {}
  for (const key of localKeys) {
    let edit;
    try { edit = JSON.parse(localStorage.getItem(key)); } catch { continue; }
    if (!edit?.version?.id) continue;
    if (!savedIds.has(edit.version.id)) {
      if (edit.version.version_stamp?.length === 10 && edit.version.created) edit.version.version_stamp = versionStamp(new Date(edit.version.created));
      add(edit.name, edit.version);
      try { await uploadLyricEdit(edit); } catch { continue; }
    }
    try { localStorage.removeItem(key); } catch {}
  }
  for(const s of library){
  const batches = new Map();
  for (const version of s.versions) {
    if (!version.src || !version.version_stamp || version.batch_suffix) continue;
    const key = version.version_stamp;
    if (!batches.has(key)) batches.set(key, []);
    batches.get(key).push(version);
  }
  for (const batch of batches.values()) {
    if (batch.length > 1) batch.forEach((version, index) => {
      version.displayVersion = version.version_stamp + ' ' + String.fromCharCode(65 + index);
    });
  }
  s.versions.sort(compareVersions);
  const b=make('button','nav-entry');b.dataset.song=s.name;b.textContent=s.name;b.onclick=()=>pickSong(s);$('songList').append(b)}const selected=read(SONG.storage+'-selected-version');const initial=library.find(s=>s.versions.some(v=>v.id===selected))||library[0];if(initial)pickSong(initial,initial.versions.find(v=>v.id===selected));const pending=read(jobKey);if(pending)followMusicJob(pending);else api('api/suno/jobs/active').then(({id})=>{if(id){save(jobKey,id);followMusicJob(id)}}).catch(()=>{});}).catch(()=>{$('audioState').textContent='歌曲列表加载失败，请刷新'});
})();
