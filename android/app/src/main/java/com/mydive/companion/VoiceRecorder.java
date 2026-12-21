package com.mydive.companion;

import android.annotation.SuppressLint;
import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;

import java.io.ByteArrayOutputStream;
import java.io.IOException;

/** Records mono 16 kHz 16-bit PCM and returns a WAV clip for the desktop STT. */
public final class VoiceRecorder {
    public static final int SAMPLE_RATE = 16000;
    private static final int MAX_SECONDS = 60;

    private AudioRecord audioRecord;
    private Thread readThread;
    private volatile boolean recording;
    private final ByteArrayOutputStream pcm = new ByteArrayOutputStream();
    private volatile String error;

    public boolean isRecording() {
        return recording;
    }

    @SuppressLint("MissingPermission")
    public void start() throws IOException {
        if (recording) {
            return;
        }
        int minBuffer = AudioRecord.getMinBufferSize(
                SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT);
        if (minBuffer <= 0) {
            minBuffer = 4096;
        }
        pcm.reset();
        error = null;
        try {
            audioRecord = new AudioRecord(
                    MediaRecorder.AudioSource.MIC,
                    SAMPLE_RATE,
                    AudioFormat.CHANNEL_IN_MONO,
                    AudioFormat.ENCODING_PCM_16BIT,
                    Math.max(minBuffer * 2, 8192));
        } catch (Exception exc) {
            throw new IOException(exc.getMessage() == null ? exc.getClass().getSimpleName() : exc.getMessage());
        }
        if (audioRecord.getState() != AudioRecord.STATE_INITIALIZED) {
            try {
                audioRecord.release();
            } catch (Exception ignored) {
                // ignore
            }
            audioRecord = null;
            throw new IOException("AudioRecord not initialized");
        }
        recording = true;
        final AudioRecord record = audioRecord;
        readThread = new Thread(() -> {
            byte[] buffer = new byte[2048];
            int maxBytes = SAMPLE_RATE * 2 * MAX_SECONDS;
            try {
                record.startRecording();
                while (recording && pcm.size() < maxBytes) {
                    int read = record.read(buffer, 0, buffer.length);
                    if (read > 0) {
                        synchronized (pcm) {
                            pcm.write(buffer, 0, read);
                        }
                    } else if (read < 0) {
                        error = "AudioRecord read error " + read;
                        break;
                    }
                }
            } catch (Exception exc) {
                error = exc.getMessage() == null ? exc.getClass().getSimpleName() : exc.getMessage();
            }
        }, "mydive-voice-recorder");
        readThread.setDaemon(true);
        readThread.start();
    }

    public byte[] stopAndGetWav() {
        recording = false;
        AudioRecord record = audioRecord;
        Thread thread = readThread;
        audioRecord = null;
        readThread = null;
        if (thread != null) {
            try {
                thread.join(800);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
        if (record != null) {
            try {
                record.stop();
            } catch (Exception ignored) {
                // ignore
            }
            try {
                record.release();
            } catch (Exception ignored) {
                // ignore
            }
        }
        byte[] pcmBytes;
        synchronized (pcm) {
            pcmBytes = pcm.toByteArray();
        }
        if (pcmBytes.length == 0) {
            return null;
        }
        return wavBytes(pcmBytes);
    }

    public void cancel() {
        recording = false;
        AudioRecord record = audioRecord;
        Thread thread = readThread;
        audioRecord = null;
        readThread = null;
        if (thread != null) {
            try {
                thread.join(300);
            } catch (InterruptedException ignored) {
                Thread.currentThread().interrupt();
            }
        }
        if (record != null) {
            try {
                record.stop();
            } catch (Exception ignored) {
                // ignore
            }
            try {
                record.release();
            } catch (Exception ignored) {
                // ignore
            }
        }
    }

    public static byte[] wavBytes(byte[] pcmBytes) {
        int dataSize = pcmBytes.length;
        byte[] wav = new byte[44 + dataSize];
        writeAscii(wav, 0, "RIFF");
        writeInt(wav, 4, 36 + dataSize);
        writeAscii(wav, 8, "WAVE");
        writeAscii(wav, 12, "fmt ");
        writeInt(wav, 16, 16);
        writeShort(wav, 20, 1);
        writeShort(wav, 22, 1);
        writeInt(wav, 24, SAMPLE_RATE);
        writeInt(wav, 28, SAMPLE_RATE * 2);
        writeShort(wav, 32, 2);
        writeShort(wav, 34, 16);
        writeAscii(wav, 36, "data");
        writeInt(wav, 40, dataSize);
        System.arraycopy(pcmBytes, 0, wav, 44, dataSize);
        return wav;
    }

    private static void writeAscii(byte[] data, int offset, String value) {
        for (int i = 0; i < value.length(); i++) {
            data[offset + i] = (byte) value.charAt(i);
        }
    }

    private static void writeInt(byte[] data, int offset, int value) {
        data[offset] = (byte) (value & 0xFF);
        data[offset + 1] = (byte) ((value >> 8) & 0xFF);
        data[offset + 2] = (byte) ((value >> 16) & 0xFF);
        data[offset + 3] = (byte) ((value >> 24) & 0xFF);
    }

    private static void writeShort(byte[] data, int offset, int value) {
        data[offset] = (byte) (value & 0xFF);
        data[offset + 1] = (byte) ((value >> 8) & 0xFF);
    }
}
