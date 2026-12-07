import { prepareExperiment, compareProfiles } from './experiment.mjs';
import { Audition } from './audition.mjs';
import { toolVersion } from './capture.mjs';

const baselineHash = '0657faee6de8ca3bfa17f8c44e5c2ce69eff2ba5b318b66d22ab7a207cd59946';
const el = id => document.getElementById(id);
const now = () => new Date().toISOString();

export function flatExport(prepared) {
  const {flat, validation} = prepared;
  return {
    format:'marigold-flat-profile', schemaVersion:1, baselineSha256:baselineHash,
    hardwareWriteAllowed:false, profile:flat, validation,
    sdkConfig:{globalGain:flat.preampDb, filters:flat.bands.map(band => ({
      type:band.type, freq:band.frequencyHz, q:band.q, gain:band.gainDb
    }))}
  };
}

function download(name, value) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2) + '\n'], {type:'application/json'}));
  const link = document.createElement('a');
  link.href = url;
  link.download = name;
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1500);
}

export function createExperimentPanel() {
  const startedAt = now();
  const observations = [];
  const events = [];
  let backup = null;
  let prepared = null;
  let verifiedForPlayback = true;
  let latestLive = null;
  let audioMessage = '';
  let loadingTrack = false;
  let generation = 0;

  function log(action, details = {}) {
    events.push({timestamp: now(), action, ...details});
  }

  function renderAudio(state) {
    el('track').disabled = !prepared || !verifiedForPlayback;
    el('play').disabled = !state.loaded || state.playing || loadingTrack;
    el('pause').disabled = !state.playing;
    el('original').disabled = !state.loaded || loadingTrack;
    el('flat').disabled = !state.loaded || !state.canFlat || loadingTrack;
    el('original').setAttribute('aria-pressed', String(state.mode === 'original'));
    el('flat').setAttribute('aria-pressed', String(state.mode === 'flat'));
    if (!prepared) {
      el('audio-state').textContent = 'この試聴欄は開発時の初回バックアップの検証後に利用できます。';
    } else if (!verifiedForPlayback) {
      el('audio-state').textContent = '実機を再選択してEQを読み取り、初回バックアップとの一致を確認してください。';
    } else if (audioMessage) {
      el('audio-state').textContent = audioMessage;
    } else if (state.preparing || loadingTrack) {
      el('audio-state').textContent = '音源と逆補正を準備しています。';
    } else if (state.loaded) {
      const gain = Number.isFinite(state.headroomDb) ? ' ／ 共通ゲイン ' + state.headroomDb.toFixed(1) + ' dB' : '';
      el('audio-state').textContent = state.fileName + ' ／ ' + (state.playing ? '再生中' : '停止中') +
        ' ／ ' + (state.mode === 'flat' ? 'B · Flat' : 'A · Original') + gain + (state.reason ? ' ／ ' + state.reason : '');
    } else {
      el('audio-state').textContent = state.reason || '音源を選ぶと試聴できます。';
    }
  }

  const player = new Audition({onChange: renderAudio});
  function stopAudition() {
    generation++;
    loadingTrack = false;
    audioMessage = '';
    el('track').value = '';
    player.setProfile(verifiedForPlayback && prepared ? prepared.original : null);
    renderAudio(player.state);
  }

  function compare(entry) {
    if (!prepared) return;
    try {
      const actual = prepareExperiment(entry.report).original;
      entry.comparison = compareProfiles(prepared.original, actual);
      entry.matchesFlatParametersAndCoefficients = compareProfiles(prepared.flat, actual);
    } catch (error) {
      entry.comparison = {matches: false, unavailable: true, reason: error.message};
    }
    if (entry === latestLive) {
      verifiedForPlayback = entry.comparison.matches && !entry.report.disconnectedAt;
      if (!verifiedForPlayback) stopAudition();
      else if (!player.state.loaded && !loadingTrack) player.setProfile(prepared.original);
      renderAudio(player.state);
      const message = entry.comparison.unavailable ? entry.comparison.reason :
        entry.comparison.matches ? 'スロット・設定値・全40係数が初回記録と一致しました。' :
          '初回記録と相違があります。' + entry.comparison.differences.join(' ／ ');
      const flat = entry.matchesFlatParametersAndCoefficients;
      el('comparison').textContent = message +
        (flat ? ' ／ Flat候補のパラメーター・係数との一致：' + (flat.matches ? 'あり' : 'なし') : '') +
        (entry.report.disconnectedAt ? ' ／ 取り外しを検出しました。' : '');
    }
  }

  async function initBackup() {
    try {
      const response = await fetch('./backups/original.json', {cache:'no-store'});
      if (response.status === 404) {
        el('reference-status').textContent = '開発時の基準ファイルはローカル保管です。機器を選択してEQを読み取り、単体診断JSONを保存できます。';
        el('comparison').textContent = '初回バックアップは未配置です。';
        log('baseline-unavailable');
        return;
      }
      if (!response.ok) throw new Error('ローカルの基準ファイルを開けませんでした。');
      const bytes = await response.arrayBuffer();
      const hashBytes = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
      const digest = Array.from(hashBytes, n => n.toString(16).padStart(2,'0')).join('');
      if (digest !== baselineHash) throw new Error('初回バックアップのSHA-256が不一致です。');
      const snapshot = JSON.parse(new TextDecoder().decode(bytes));
      prepared = prepareExperiment(snapshot);
      backup = snapshot;
      el('coefficient-status').textContent = '8段のOriginalと逆フィルターの安定性、Flatの量子化後の伝達関数1を確認。表示パラメーターから再計算して実機の生係数と一致したのは ' +
        prepared.validation.exactCoefficientCount + ' / 40 語。試聴には実機の生係数を使用します。';
      el('reference-status').textContent = '初回記録 2026-12-04 04:46 JST ／ スロット ' +
        prepared.original.slot + ' ／ 8バンド・生応答・SHA-256を照合済み。Flatは全8バンド 0 dB。';
      el('save-flat').disabled = false;
      el('save-original').hidden = false;
      for (const entry of observations) if (entry.report.eq || entry.kind === 'live-read') compare(entry);
      if (verifiedForPlayback) player.setProfile(prepared.original);
      log('baseline-validated', {sha256: digest});
    } catch (err) {
      prepared = null;
      el('reference-status').textContent = 'Original準備エラー ／ ' + err.message;
      log('baseline-failed', {error:err.message});
    } finally {
      renderAudio(player.state);
    }
  }

  el('track').addEventListener('change', async e => {
    const file = e.target.files[0];
    e.target.value = '';
    if (!file || !verifiedForPlayback || !prepared) return;
    const token = ++generation;
    audioMessage = '';
    loadingTrack = true;
    renderAudio(player.state);
    log('load-audio', {name:file.name, size:file.size, type:file.type});
    try {
      await player.load(file);
      if (token === generation) log('audio-ready', {state:player.state});
    } catch (err) {
      if (token === generation) {
        audioMessage = err.message;
        log('audio-error', {error:err.message});
      }
    } finally {
      if (token === generation) {
        loadingTrack = false;
        renderAudio(player.state);
      }
    }
  });
  for (const id of ['original','flat','play','pause']) {
    el(id).addEventListener('click', async () => {
      if (el(id).disabled || !verifiedForPlayback) return;
      const token = generation;
      try {
        audioMessage = '';
        if (id === 'play') await player.play();
        else if (id === 'pause') player.pause();
        else player.setMode(id);
        if (token === generation) log(id, {state:player.state});
      } catch (err) {
        if (token === generation) {
          audioMessage = err.message;
          log('audio-error', {actionRequested:id, error:err.message});
        }
      }
      renderAudio(player.state);
    });
  }
  el('save-flat').addEventListener('click', () => {
    if (!prepared) return;
    log('flat-profile-export');
    download('marigold-flat-profile.json', flatExport(prepared));
  });
  el('save-experiment').addEventListener('click', () => {
    const at = now();
    log('export');
    download('marigold-experiment-' + at.replace(/[:.]/g,'-') + '.json', {
      format:'marigold-experiment', schemaVersion:1, toolVersion, startedAt, exportedAt:at,
      baseline: {sha256:backup ? baselineHash : null, capture:backup}, profiles:prepared, observations, events,
      hardware:{writesAllowed:false, writesPerformed:0, writeReadback:'not-performed', restoration:'not-performed',
        reason:'Marigoldのスロット7の退避・復元と0への復帰が未確認。'},
      audition:{method:'host-inverse-of-captured-eight-biquads', outputDevice:'OS-selected; not verified by WebHID',
        state:player.state, note:el('listening-note').value}
    });
  });
  initBackup();

  return {
    observe(report, kind) {
      const entry = {kind, observedAt:now(), report};
      observations.push(entry);
      if (kind === 'live-read') latestLive = entry;
      if (report.eq || kind === 'live-read') compare(entry);
    },
    selectionChanged(reason) {
      if (reason === 'disconnect' || reason === 'picker') {
        verifiedForPlayback = false;
        latestLive = null;
        if (prepared) el('comparison').textContent = '実機の再読み出し待ち。';
      }
      stopAudition();
      log(reason);
    }
  };
}
