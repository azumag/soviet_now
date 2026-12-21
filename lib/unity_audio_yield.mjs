// Broadcast yield (ADR 0009) 中の Unity 内蔵 BGM/SE を抑止するための純粋計算。
//
// ゲーム本体の BGM/SE は Chrome の WebAudio 経由で配信 sink へ乗るため、
// external_game_audio.mjs の yield 抑制だけでは PiP/裏進行中も鳴り続ける。
// 既存の AudioManager.SetBGMVolume / SetSEVolume スライダー (0..10) を
// yield 中だけ 0 にし、解除後に前景の設定値へ戻す。
// 'off'/'' は従来どおり「そのスライダーを触らない」意味なので、復帰時は
// Unity の既定値 3 を使う。

export const UNITY_DEFAULT_VOLUME = 3;

export function parseUnityVolume(raw, fallback = null) {
  if (raw == null) return fallback;
  const text = String(raw).trim();
  if (text === '' || text.toLowerCase() === 'off') return fallback;
  const value = Number(text);
  return Number.isFinite(value) ? value : fallback;
}

export function unityForegroundVolumes(env = process.env) {
  return {
    bgm: parseUnityVolume(env.SOREN_BGM_VOLUME ?? 'off'),
    se: parseUnityVolume(env.SOREN_SE_VOLUME ?? '1.5'),
  };
}

export function unityRestoreVolumes(foreground) {
  return {
    bgm: foreground && Number.isFinite(foreground.bgm) ? foreground.bgm : UNITY_DEFAULT_VOLUME,
    se: foreground && Number.isFinite(foreground.se) ? foreground.se : UNITY_DEFAULT_VOLUME,
  };
}

export function unityYieldTargets(foreground, yieldActive) {
  if (yieldActive) return { bgm: 0, se: 0, muted: true };
  return {
    bgm: foreground && Number.isFinite(foreground.bgm) ? foreground.bgm : null,
    se: foreground && Number.isFinite(foreground.se) ? foreground.se : null,
    muted: false,
  };
}
