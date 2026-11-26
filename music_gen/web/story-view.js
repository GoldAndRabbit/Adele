(()=>{const by=id=>document.getElementById(id);let drafts={};try{drafts=JSON.parse(localStorage.getItem(SONG.storage+'-story-v1')||'{}')}catch{}try{if(localStorage.getItem(SONG.storage+'-story-revision')!==SONG.story_revision){localStorage.setItem(SONG.storage+'-story-before-'+SONG.story_revision,JSON.stringify(drafts));for(const [i,part] of STORY_STAGES.entries()){if(drafts[i]===undefined||drafts[i]===window.STORY_PREVIOUS[i][3])drafts[i]=part[3]}localStorage.setItem(SONG.storage+'-story-v1',JSON.stringify(drafts));localStorage.setItem(SONG.storage+'-story-revision',SONG.story_revision)}}catch{}for(const [i,part] of STORY_STAGES.entries()){const article=document.createElement('article');article.className='story-stage';const h=document.createElement('h2');h.textContent=part[0]+' / '+part[1];const purpose=document.createElement('p');purpose.className='story-purpose';purpose.textContent=part[2];const input=document.createElement('textarea');input.value=drafts[i]??part[3];input.setAttribute('aria-label',part[0]+'故事正文');const grow=()=>{input.style.height='auto';input.style.height=input.scrollHeight+'px'};input.oninput=()=>{drafts[i]=input.value;try{localStorage.setItem(SONG.storage+'-story-v1',JSON.stringify(drafts));by('storySave').textContent='故事已保存在此浏览器'}catch{by('storySave').textContent='保存失败，请复制保留'}grow()};const detail=document.createElement('p');detail.className='story-detail';detail.textContent=part[4];article.append(h,purpose,input,detail);by('storyStages').append(article)}
const story = by('storyView');
function resizeStory() {
  if (story.hidden) return;
  for (const field of story.querySelectorAll('textarea')) {
    field.style.height = 'auto';
    field.style.height = field.scrollHeight + 'px';
  }
}
story.addEventListener('showstory', resizeStory);
window.addEventListener('resize', resizeStory);
})();
