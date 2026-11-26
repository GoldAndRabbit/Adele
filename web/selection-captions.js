/* Same ASS renderer as the review page; no extra video encode while browsing. */
window.selectionCaptions = (box, video, playback, onError = () => {}) => {
  let renderer, request, disposed = false;
  const fit = () => renderer?.layout(video.clientWidth, video.clientHeight,
    video.videoWidth && video.videoHeight ? video.videoWidth / video.videoHeight : 16 / 9);
  const tick = () => {
    if (!renderer) return;
    const time = video.currentTime - (playback.subtitle_offset || 0);
    renderer.render(renderer.ass.events.filter(row => time >= row.start && time < row.end));
  };
  const load = async () => {
    if (!playback.ass_url || renderer || request || disposed) return;
    request = new AbortController();
    try {
      const response = await fetch(playback.ass_url, {signal: request.signal});
      if (!response.ok) throw new Error("精校字幕加载失败");
      const text = await response.text();
      if (disposed) return;
      renderer = new SubRenderer(box, parseAss(text));
      fit(); tick();
    } catch (error) {
      if (error.name !== "AbortError") onError(error.message);
    } finally { request = null; }
  };
  const observer = new ResizeObserver(fit);
  observer.observe(video);
  video.addEventListener("play", load);
  video.addEventListener("loadedmetadata", fit);
  video.addEventListener("timeupdate", tick);
  video.addEventListener("seeked", tick);
  if (!video.paused) load();
  return () => {
    disposed = true;
    request?.abort();
    observer.disconnect();
    video.removeEventListener("play", load);
    video.removeEventListener("loadedmetadata", fit);
    video.removeEventListener("timeupdate", tick);
    video.removeEventListener("seeked", tick);
    Object.values(renderer?.layers || {}).forEach(layer => layer.remove());
  };
};
