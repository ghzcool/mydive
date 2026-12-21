package com.mydive.companion;

import android.os.Handler;
import android.os.Looper;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.atomic.AtomicInteger;

/** Encrypted JSON-RPC client with a long-polling event stream. */
public final class CompanionClient {
    public interface Listener {
        void onConnectionState(boolean connected, String message);

        void onAuthFailed(String reason);

        void onSnapshot(JSONObject snapshot);

        void onEvent(String type, JSONObject data);

        void onAudio(String utteranceId, int chunkIndex, byte[] wav);

        void onCommandResult(boolean ok, String error);

        void onVoiceResult(boolean ok, String transcript, boolean accepted, String error);

        void onControlResult(String op, boolean ok);
    }

    private static final int CONNECT_TIMEOUT_MS = 15000;
    private static final int EVENTS_TIMEOUT_S = 25;
    private static final int EVENTS_READ_TIMEOUT_MS = 40000;

    private final PairingProfile profile;
    private final Listener listener;
    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private final ExecutorService pollExecutor;
    private final ExecutorService callExecutor;
    private volatile boolean running = false;
    private volatile HttpURLConnection activeConnection;

    public CompanionClient(PairingProfile profile, Listener listener) {
        this.profile = profile;
        this.listener = listener;
        AtomicInteger pollCounter = new AtomicInteger();
        AtomicInteger callCounter = new AtomicInteger();
        ThreadFactory pollFactory = runnable -> {
            Thread thread = new Thread(runnable, "mydive-poll-" + pollCounter.incrementAndGet());
            thread.setDaemon(true);
            return thread;
        };
        ThreadFactory callFactory = runnable -> {
            Thread thread = new Thread(runnable, "mydive-rpc-" + callCounter.incrementAndGet());
            thread.setDaemon(true);
            return thread;
        };
        this.pollExecutor = Executors.newSingleThreadExecutor(pollFactory);
        this.callExecutor = Executors.newCachedThreadPool(callFactory);
    }

    public void start() {
        if (running) {
            return;
        }
        running = true;
        pollExecutor.execute(this::pollLoop);
    }

    public void stop() {
        running = false;
        HttpURLConnection connection = activeConnection;
        if (connection != null) {
            try {
                connection.disconnect();
            } catch (Exception ignored) {
                // ignore
            }
        }
        pollExecutor.shutdownNow();
        callExecutor.shutdownNow();
    }

    private void post(Runnable runnable) {
        mainHandler.post(() -> {
            if (running) {
                try {
                    runnable.run();
                } catch (Exception ignored) {
                    // UI callbacks must never crash the poller
                }
            }
        });
    }

    private void postTerminal(Runnable runnable) {
        mainHandler.post(() -> {
            try {
                runnable.run();
            } catch (Exception ignored) {
                // ignore
            }
        });
    }

    private void syncServerClock() {
        HttpURLConnection connection = null;
        try {
            URL url = new URL(profile.url + "/health");
            connection = (HttpURLConnection) url.openConnection();
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(CONNECT_TIMEOUT_MS);
            connection.setRequestMethod("GET");
            connection.setUseCaches(false);
            connection.setRequestProperty("Accept", "application/json");
            if (connection.getResponseCode() == HttpURLConnection.HTTP_OK) {
                String text = readAll(connection.getInputStream());
                JSONObject body = new JSONObject(text);
                long serverTime = body.optLong("time", 0L);
                if (serverTime > 0L) {
                    CompanionCrypto.setServerTimeSeconds(serverTime);
                }
            }
        } catch (Exception ignored) {
            // Keep the current clock offset; the request envelope still carries a timestamp.
        } finally {
            if (connection != null) {
                try {
                    connection.disconnect();
                } catch (Exception ignored) {
                    // ignore
                }
            }
        }
    }

    private void pollLoop() {
        syncServerClock();
        long since = -1;
        long backoffMs = 1000;
        boolean hadConnection = false;
        try {
            while (running) {
                try {
                    if (since < 0) {
                        JSONObject request = new JSONObject().put("op", "snapshot");
                        JSONObject response = rpcBlocking(request, CONNECT_TIMEOUT_MS);
                        JSONObject snapshot = requireOk(response).optJSONObject("snapshot");
                        if (snapshot == null) {
                            throw new IOException("missing snapshot");
                        }
                        JSONObject copy = new JSONObject(snapshot.toString());
                        post(() -> listener.onSnapshot(copy));
                        since = snapshot.optLong("seq", 0);
                    } else {
                        JSONObject request = new JSONObject()
                                .put("op", "events")
                                .put("since", since)
                                .put("timeout_s", EVENTS_TIMEOUT_S);
                        JSONObject response = requireOk(rpcBlocking(request, EVENTS_READ_TIMEOUT_MS));
                        if (response.optBoolean("reset", false)) {
                            JSONObject snapshot = response.optJSONObject("snapshot");
                            if (snapshot != null) {
                                JSONObject copy = new JSONObject(snapshot.toString());
                                post(() -> listener.onSnapshot(copy));
                                since = snapshot.optLong("seq", since);
                            }
                        }
                        JSONArray events = response.optJSONArray("events");
                        if (events != null) {
                            for (int i = 0; i < events.length(); i++) {
                                JSONObject event = events.optJSONObject(i);
                                if (event == null) {
                                    continue;
                                }
                                long seq = event.optLong("seq", 0);
                                if (seq > since) {
                                    since = seq;
                                }
                                dispatchEvent(event);
                            }
                        }
                        long next = response.optLong("next", since);
                        if (next > since) {
                            since = next;
                        }
                    }
                    backoffMs = 1000;
                    if (!hadConnection) {
                        hadConnection = true;
                    }
                    post(() -> listener.onConnectionState(true, ""));
                } catch (CompanionCrypto.AuthException auth) {
                    final String reason = auth.getMessage() == null ? "unauthorized" : auth.getMessage();
                    if (running) {
                        postTerminal(() -> listener.onAuthFailed(reason));
                    }
                    running = false;
                    break;
                } catch (Exception exc) {
                    if (!running) {
                        break;
                    }
                    hadConnection = false;
                    final String message = exc.getMessage() == null
                            ? exc.getClass().getSimpleName() : exc.getMessage();
                    post(() -> listener.onConnectionState(false, message));
                    try {
                        Thread.sleep(backoffMs);
                    } catch (InterruptedException interrupted) {
                        if (!running) {
                            break;
                        }
                    }
                    backoffMs = Math.min(backoffMs * 2, 10000);
                }
            }
        } finally {
            // Nothing else to release here; stop() owns the executors.
        }
    }

    private void dispatchEvent(JSONObject event) {
        String type = event.optString("type", "");
        JSONObject data = event.optJSONObject("data");
        if (data == null) {
            data = new JSONObject();
        }
        if ("audio".equals(type)) {
            byte[] wav;
            try {
                wav = CompanionCrypto.decodeB64u(data.optString("data", ""));
            } catch (Exception exc) {
                return;
            }
            final String utteranceId = data.optString("utterance_id", "");
            final int chunkIndex = data.optInt("chunk_index", 0);
            final byte[] bytes = wav;
            post(() -> listener.onAudio(utteranceId, chunkIndex, bytes));
            return;
        }
        final JSONObject copy;
        try {
            copy = new JSONObject(data.toString());
        } catch (Exception exc) {
            return;
        }
        post(() -> listener.onEvent(type, copy));
    }

    private JSONObject requireOk(JSONObject response) throws IOException {
        if (!response.optBoolean("ok", false)) {
            String error = response.optString("error", "rpc failed");
            String message = response.optString("message", "");
            throw new IOException(message.isEmpty() ? error : message);
        }
        return response;
    }

    private JSONObject rpcBlocking(JSONObject payload, int readTimeoutMs) throws Exception {
        HttpURLConnection connection = null;
        try {
            URL url = new URL(profile.url + "/api/v1/rpc");
            connection = (HttpURLConnection) url.openConnection();
            activeConnection = connection;
            connection.setConnectTimeout(CONNECT_TIMEOUT_MS);
            connection.setReadTimeout(readTimeoutMs);
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setDoInput(true);
            connection.setInstanceFollowRedirects(false);
            connection.setUseCaches(false);
            connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
            connection.setRequestProperty("Accept", "application/json");
            connection.setRequestProperty("Cache-Control", "no-store");
            JSONObject sealed = CompanionCrypto.seal(profile.key, payload, true);
            byte[] body = sealed.toString().getBytes(StandardCharsets.UTF_8);
            connection.setFixedLengthStreamingMode(body.length);
            try (OutputStream output = connection.getOutputStream()) {
                output.write(body);
            }
            int code = connection.getResponseCode();
            if (code == HttpURLConnection.HTTP_UNAUTHORIZED) {
                String reason = "unauthorized";
                try {
                    String errorText = readAll(connection.getErrorStream());
                    JSONObject errorBody = new JSONObject(errorText);
                    reason = errorBody.optString("reason", errorBody.optString("error", reason));
                } catch (Exception ignored) {
                    // keep generic reason
                }
                throw new CompanionCrypto.AuthException(reason);
            }
            InputStream stream = code >= 200 && code < 300
                    ? connection.getInputStream() : connection.getErrorStream();
            String text = readAll(stream);
            if (code != HttpURLConnection.HTTP_OK) {
                throw new IOException("HTTP " + code);
            }
            JSONObject envelope = new JSONObject(text);
            return CompanionCrypto.open(profile.key, envelope, true);
        } finally {
            if (activeConnection == connection) {
                activeConnection = null;
            }
            if (connection != null) {
                try {
                    connection.disconnect();
                } catch (Exception ignored) {
                    // ignore
                }
            }
        }
    }

    private static String readAll(InputStream stream) throws IOException {
        if (stream == null) {
            return "";
        }
        try (InputStream input = stream; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] buffer = new byte[16384];
            int read;
            while ((read = input.read(buffer)) != -1) {
                output.write(buffer, 0, read);
            }
            return output.toString(StandardCharsets.UTF_8.name());
        }
    }

    public void sendCommand(String text) {
        if (!running) {
            return;
        }
        callExecutor.execute(() -> {
            try {
                JSONObject response = requireOk(rpcBlocking(
                        new JSONObject().put("op", "command").put("text", text), CONNECT_TIMEOUT_MS));
                boolean accepted = response.optBoolean("accepted", true);
                post(() -> listener.onCommandResult(accepted, accepted ? "" : response.optString("error", "")));
            } catch (CompanionCrypto.AuthException auth) {
                final String reason = auth.getMessage() == null ? "unauthorized" : auth.getMessage();
                postTerminal(() -> listener.onAuthFailed(reason));
            } catch (Exception exc) {
                String message = exc.getMessage() == null ? exc.getClass().getSimpleName() : exc.getMessage();
                post(() -> listener.onCommandResult(false, message));
            }
        });
    }

    public void sendVoice(byte[] wav) {
        if (!running) {
            return;
        }
        final String encoded = CompanionCrypto.encodeB64u(wav);
        callExecutor.execute(() -> {
            try {
                JSONObject response = requireOk(rpcBlocking(
                        new JSONObject().put("op", "voice").put("audio", encoded), 180000));
                String transcript = response.optString("transcript", "");
                boolean accepted = response.optBoolean("accepted", false);
                post(() -> listener.onVoiceResult(true, transcript, accepted, ""));
            } catch (CompanionCrypto.AuthException auth) {
                final String reason = auth.getMessage() == null ? "unauthorized" : auth.getMessage();
                postTerminal(() -> listener.onAuthFailed(reason));
            } catch (Exception exc) {
                String message = exc.getMessage() == null ? exc.getClass().getSimpleName() : exc.getMessage();
                post(() -> listener.onVoiceResult(false, "", false, message));
            }
        });
    }

    public void sendControl(String op) {
        if (!running) {
            return;
        }
        final String operation = op;
        callExecutor.execute(() -> {
            try {
                JSONObject response = requireOk(rpcBlocking(
                        new JSONObject().put("op", operation), CONNECT_TIMEOUT_MS));
                boolean ok = response.optBoolean("ok", false);
                post(() -> listener.onControlResult(operation, ok));
            } catch (CompanionCrypto.AuthException auth) {
                final String reason = auth.getMessage() == null ? "unauthorized" : auth.getMessage();
                postTerminal(() -> listener.onAuthFailed(reason));
            } catch (Exception exc) {
                post(() -> listener.onControlResult(operation, false));
            }
        });
    }
}
