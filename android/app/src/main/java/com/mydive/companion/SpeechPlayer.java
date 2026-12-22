package com.mydive.companion;

import android.media.AudioAttributes;
import android.media.AudioFormat;
import android.media.AudioTrack;
import android.os.SystemClock;

import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.TreeMap;

/**
 * Plays WAV speech chunks sequentially from the desktop, stoppable on cancel/new
 * utterance, and keeps the latest spoken answer chunks cached for local "replay".
 */
public final class SpeechPlayer {
    private final Object lock = new Object();
    private final ArrayDeque<byte[]> queue = new ArrayDeque<>();
    private volatile boolean running = true;
    private volatile int generation = 0;
    private AudioTrack activeTrack;
    private final Thread worker;

    private final TreeMap<Integer, byte[]> currentChunks = new TreeMap<>();
    private String currentUtteranceId = "";
    private String mutedUtteranceId = "";
    private final ArrayList<byte[]> lastReplayChunks = new ArrayList<>();

    public SpeechPlayer() {
        worker = new Thread(this::workerLoop, "mydive-speech-player");
        worker.setDaemon(true);
        worker.start();
    }

    /** Begin a new desktop speech utterance: stop the previous playback and reset collection. */
    public void beginUtterance(String utteranceId) {
        String uid = utteranceId == null ? "" : utteranceId;
        AudioTrack track;
        synchronized (lock) {
            if (!running) {
                return;
            }
            generation++;
            queue.clear();
            track = activeTrack;
            activeTrack = null;
            mutedUtteranceId = "";
            if (uid.isEmpty() || !uid.equals(currentUtteranceId)) {
                currentUtteranceId = uid;
                currentChunks.clear();
                lastReplayChunks.clear();
            }
        }
        stopTrack(track);
    }

    /** Queue one WAV chunk for immediate sequential playback and remember it for replay. */
    public void enqueue(String utteranceId, int chunkIndex, byte[] wav) {
        if (wav == null || wav.length < 44) {
            return;
        }
        String uid = utteranceId == null ? "" : utteranceId;
        AudioTrack oldTrack = null;
        synchronized (lock) {
            if (!running) {
                return;
            }
            if (!uid.isEmpty()) {
                if (currentUtteranceId.isEmpty()) {
                    currentUtteranceId = uid;
                } else if (!uid.equals(currentUtteranceId)) {
                    // Audio arrived without a preceding start event: treat it as a new utterance.
                    generation++;
                    queue.clear();
                    oldTrack = activeTrack;
                    activeTrack = null;
                    mutedUtteranceId = "";
                    currentUtteranceId = uid;
                    currentChunks.clear();
                }
                if (!currentChunks.containsKey(chunkIndex)) {
                    currentChunks.put(chunkIndex, wav);
                }
            }
            boolean muted = !uid.isEmpty() && uid.equals(mutedUtteranceId);
            if (!muted) {
                queue.addLast(wav);
                lock.notifyAll();
            }
        }
        if (oldTrack != null) {
            stopTrack(oldTrack);
        }
    }

    /** Mark the desktop utterance finished and publish its collected chunks as replayable. */
    public void endUtterance(String utteranceId) {
        String uid = utteranceId == null ? "" : utteranceId;
        synchronized (lock) {
            if (!running) {
                return;
            }
            if (!uid.isEmpty() && !currentUtteranceId.isEmpty() && !uid.equals(currentUtteranceId)) {
                return;
            }
            if (!currentChunks.isEmpty()) {
                lastReplayChunks.clear();
                lastReplayChunks.addAll(currentChunks.values());
            }
        }
    }

    /** Stop current playback and ignore the remainder of the active utterance, keeping replay cache. */
    public void stopPlayback() {
        AudioTrack track;
        synchronized (lock) {
            generation++;
            queue.clear();
            track = activeTrack;
            activeTrack = null;
            if (!currentUtteranceId.isEmpty()) {
                mutedUtteranceId = currentUtteranceId;
            }
        }
        stopTrack(track);
    }

    /** Backwards-compatible alias used by older callers; keeps replay cache. */
    public void clear() {
        stopPlayback();
    }

    public boolean hasReplayAudio() {
        synchronized (lock) {
            return !lastReplayChunks.isEmpty();
        }
    }

    /** Replay the latest complete spoken answer from the phone's local WAV cache. */
    public boolean replayLast() {
        AudioTrack track;
        synchronized (lock) {
            if (!running || lastReplayChunks.isEmpty()) {
                return false;
            }
            generation++;
            queue.clear();
            track = activeTrack;
            activeTrack = null;
            mutedUtteranceId = "";
            for (byte[] chunk : lastReplayChunks) {
                queue.addLast(chunk);
            }
            lock.notifyAll();
        }
        stopTrack(track);
        return true;
    }

    public void shutdown() {
        AudioTrack track;
        synchronized (lock) {
            running = false;
            generation++;
            queue.clear();
            track = activeTrack;
            activeTrack = null;
            currentChunks.clear();
            lastReplayChunks.clear();
            currentUtteranceId = "";
            mutedUtteranceId = "";
            lock.notifyAll();
        }
        stopTrack(track);
        try {
            worker.join(500);
        } catch (InterruptedException ignored) {
            Thread.currentThread().interrupt();
        }
    }

    private void workerLoop() {
        while (running) {
            byte[] wav;
            int gen;
            synchronized (lock) {
                while (running && queue.isEmpty()) {
                    try {
                        lock.wait(500);
                    } catch (InterruptedException exc) {
                        if (!running) {
                            return;
                        }
                    }
                }
                if (!running) {
                    return;
                }
                gen = generation;
                wav = queue.pollFirst();
            }
            if (wav != null) {
                playWav(wav, gen);
            }
        }
    }

    private void playWav(byte[] wav, int gen) {
        WavInfo info;
        try {
            info = parseWav(wav);
        } catch (Exception exc) {
            return;
        }
        if (!running || generation != gen) {
            return;
        }
        int minBuffer;
        try {
            minBuffer = AudioTrack.getMinBufferSize(
                    info.sampleRate, info.channelMask(), AudioFormat.ENCODING_PCM_16BIT);
        } catch (Exception exc) {
            return;
        }
        if (minBuffer <= 0) {
            minBuffer = 4096;
        }
        AudioTrack track = null;
        try {
            AudioAttributes attributes = new AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build();
            AudioFormat format = new AudioFormat.Builder()
                    .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(info.sampleRate)
                    .setChannelMask(info.channelMask())
                    .build();
            track = new AudioTrack.Builder()
                    .setAudioAttributes(attributes)
                    .setAudioFormat(format)
                    .setBufferSizeInBytes(Math.max(minBuffer, 4096))
                    .setTransferMode(AudioTrack.MODE_STREAM)
                    .build();
            if (track.getState() != AudioTrack.STATE_INITIALIZED) {
                return;
            }
            synchronized (lock) {
                if (!running || generation != gen) {
                    stopTrack(track);
                    return;
                }
                activeTrack = track;
            }
            track.play();
            int offset = 0;
            int chunk = 2048;
            while (offset < info.pcm.length && running && generation == gen) {
                int size = Math.min(chunk, info.pcm.length - offset);
                int written = track.write(info.pcm, offset, size);
                if (written <= 0) {
                    break;
                }
                offset += written;
            }
            long frames = info.pcm.length / (2L * info.channels);
            long deadline = SystemClock.elapsedRealtime()
                    + (frames * 1000L / Math.max(1, info.sampleRate)) + 3000;
            while (running && generation == gen && SystemClock.elapsedRealtime() < deadline) {
                if (track.getPlayState() != AudioTrack.PLAYSTATE_PLAYING) {
                    break;
                }
                if (track.getPlaybackHeadPosition() >= frames) {
                    break;
                }
                try {
                    Thread.sleep(15);
                } catch (InterruptedException exc) {
                    break;
                }
            }
        } catch (Exception ignored) {
            // Audio device errors must never crash polling/UI threads.
        } finally {
            if (track != null) {
                stopTrack(track);
                synchronized (lock) {
                    if (activeTrack == track) {
                        activeTrack = null;
                    }
                }
            }
        }
    }

    private static void stopTrack(AudioTrack track) {
        if (track == null) {
            return;
        }
        try {
            if (track.getPlayState() == AudioTrack.PLAYSTATE_PLAYING) {
                track.pause();
            }
        } catch (Exception ignored) {
            // ignore
        }
        try {
            track.flush();
        } catch (Exception ignored) {
            // ignore
        }
        try {
            track.stop();
        } catch (Exception ignored) {
            // ignore
        }
        try {
            track.release();
        } catch (Exception ignored) {
            // ignore
        }
    }

    private static final class WavInfo {
        final int sampleRate;
        final int channels;
        final byte[] pcm;

        WavInfo(int sampleRate, int channels, byte[] pcm) {
            this.sampleRate = sampleRate;
            this.channels = channels;
            this.pcm = pcm;
        }

        int channelMask() {
            return channels == 2 ? AudioFormat.CHANNEL_OUT_STEREO : AudioFormat.CHANNEL_OUT_MONO;
        }
    }

    private static WavInfo parseWav(byte[] wav) throws Exception {
        if (wav.length < 44
                || wav[0] != 'R' || wav[1] != 'I' || wav[2] != 'F' || wav[3] != 'F'
                || wav[8] != 'W' || wav[9] != 'A' || wav[10] != 'V' || wav[11] != 'E') {
            throw new IllegalArgumentException("not a RIFF WAV");
        }
        int channels = 1;
        int sampleRate = 16000;
        int bits = 16;
        int dataOffset = -1;
        int dataLength = 0;
        int pos = 12;
        while (pos + 8 <= wav.length) {
            String id = new String(wav, pos, 4, StandardCharsets.US_ASCII);
            int size = leInt(wav, pos + 4);
            int body = pos + 8;
            if ("fmt ".equals(id) && size >= 16 && body + 16 <= wav.length) {
                channels = leShort(wav, body + 2);
                sampleRate = leInt(wav, body + 4);
                bits = leShort(wav, body + 14);
            } else if ("data".equals(id)) {
                dataOffset = body;
                dataLength = Math.min(Math.max(0, size), wav.length - body);
                break;
            }
            if (size < 0) {
                break;
            }
            pos = body + size + (size & 1);
        }
        if (dataOffset < 0 || bits != 16 || (channels != 1 && channels != 2)
                || sampleRate < 4000 || sampleRate > 96000 || dataLength <= 0) {
            throw new IllegalArgumentException("unsupported WAV format");
        }
        byte[] pcm = new byte[dataLength];
        System.arraycopy(wav, dataOffset, pcm, 0, dataLength);
        return new WavInfo(sampleRate, channels, pcm);
    }

    private static int leShort(byte[] data, int offset) {
        return (data[offset] & 0xFF) | ((data[offset + 1] & 0xFF) << 8);
    }

    private static int leInt(byte[] data, int offset) {
        return (data[offset] & 0xFF)
                | ((data[offset + 1] & 0xFF) << 8)
                | ((data[offset + 2] & 0xFF) << 16)
                | ((data[offset + 3] & 0xFF) << 24);
    }
}
