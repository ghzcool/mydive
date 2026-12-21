package com.mydive.companion;

import android.Manifest;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.view.MotionEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import androidx.core.content.ContextCompat;
import androidx.lifecycle.Lifecycle;

import com.journeyapps.barcodescanner.ScanContract;
import com.journeyapps.barcodescanner.ScanOptions;

import org.json.JSONArray;
import org.json.JSONObject;

public final class MainActivity extends AppCompatActivity implements CompanionClient.Listener {
    private static final int MIN_VOICE_PCM_BYTES = 16000 * 2 / 5; // ~0.2 s at 16 kHz mono 16-bit

    private PairingProfile profile;
    private CompanionClient client;
    private SpeechPlayer speechPlayer;
    private VoiceRecorder recorder;
    private boolean recording = false;

    private View pairingSection;
    private View companionSection;
    private EditText pairingUriInput;
    private TextView computerLabel;
    private View connectionDot;
    private TextView connectionStatus;
    private View stateDot;
    private TextView stateLabel;
    private TextView stateDetail;
    private TextView actionsBadge;
    private ProgressBar waitProgress;
    private LinearLayout childContainer;
    private TextView contextText;
    private ProgressBar contextProgress;
    private TextView contextUsage;
    private TextView transcriptText;
    private TextView answerText;
    private Button pttButton;
    private TextView voiceHint;
    private EditText textInput;
    private Button stopButton;
    private Button pauseButton;
    private Button compactButton;
    private Button clearButton;
    private Button unpairButton;

    private ActivityResultLauncher<ScanOptions> scanLauncher;
    private ActivityResultLauncher<String> micPermissionLauncher;

    private String state = "waiting_wake";
    private String detail = "";
    private String label = "";
    private String transcript = "";
    private String answer = "";
    private int contextPercent = 0;
    private long contextUsed = 0;
    private long contextLimit = 0;
    private JSONObject actions = null;
    private int waitProgressValue = -1; // 0..1000 or -1 hidden
    private JSONArray children = null;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        pairingSection = findViewById(R.id.pairing_section);
        companionSection = findViewById(R.id.companion_section);
        pairingUriInput = findViewById(R.id.pairing_uri_input);
        computerLabel = findViewById(R.id.computer_label);
        connectionDot = findViewById(R.id.connection_dot);
        connectionStatus = findViewById(R.id.connection_status);
        stateDot = findViewById(R.id.state_dot);
        stateLabel = findViewById(R.id.state_label);
        stateDetail = findViewById(R.id.state_detail);
        actionsBadge = findViewById(R.id.actions_badge);
        waitProgress = findViewById(R.id.wait_progress);
        childContainer = findViewById(R.id.child_container);
        contextText = findViewById(R.id.context_text);
        contextProgress = findViewById(R.id.context_progress);
        contextUsage = findViewById(R.id.context_usage);
        transcriptText = findViewById(R.id.transcript_text);
        answerText = findViewById(R.id.answer_text);
        pttButton = findViewById(R.id.ptt_button);
        voiceHint = findViewById(R.id.voice_hint);
        textInput = findViewById(R.id.text_input);
        stopButton = findViewById(R.id.stop_button);
        pauseButton = findViewById(R.id.pause_button);
        compactButton = findViewById(R.id.compact_button);
        clearButton = findViewById(R.id.clear_button);
        unpairButton = findViewById(R.id.unpair_button);

        scanLauncher = registerForActivityResult(new ScanContract(), result -> {
            if (result != null && result.getContents() != null && !result.getContents().isEmpty()) {
                pairFromUri(result.getContents());
            }
        });
        micPermissionLauncher = registerForActivityResult(
                new ActivityResultContracts.RequestPermission(),
                granted -> {
                    if (granted) {
                        voiceHint.setText(R.string.ptt_permission_granted);
                    } else {
                        voiceHint.setText(R.string.ptt_permission_needed);
                    }
                });

        findViewById(R.id.scan_button).setOnClickListener(view -> launchScan());
        findViewById(R.id.pairing_connect_button).setOnClickListener(view -> {
            String raw = pairingUriInput.getText().toString().trim();
            if (!raw.isEmpty()) {
                pairFromUri(raw);
            }
        });

        pttButton.setOnClickListener(view -> {
            // Touch listener handles press-and-hold; click is a no-op placeholder for accessibility.
        });
        pttButton.setOnTouchListener((view, event) -> handlePttTouch(event));
        voiceHint.setText(R.string.voice_hint);

        textInput.setOnEditorActionListener((view, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_SEND) {
                sendTextInput();
                return true;
            }
            return false;
        });
        findViewById(R.id.send_button).setOnClickListener(view -> sendTextInput());

        stopButton.setOnClickListener(view -> {
            if (speechPlayer != null) {
                speechPlayer.clear();
            }
            sendControl("cancel");
        });
        pauseButton.setOnClickListener(view -> sendControl("toggle_pause"));
        compactButton.setOnClickListener(view -> {
            sendControl("compact_context");
            Toast.makeText(this, R.string.compact_requested, Toast.LENGTH_SHORT).show();
        });
        clearButton.setOnClickListener(view -> new AlertDialog.Builder(this)
                .setTitle(R.string.confirm_clear_title)
                .setMessage(R.string.confirm_clear_text)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.confirm_clear, (dialog, which) -> sendControl("clear_context"))
                .show());
        unpairButton.setOnClickListener(view -> new AlertDialog.Builder(this)
                .setTitle(R.string.unpair_confirm_title)
                .setMessage(R.string.unpair_confirm_text)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.unpair, (dialog, which) -> unpair())
                .show());

        profile = SecureStore.loadProfile(this);
        if (profile != null) {
            showCompanionView();
        } else {
            showPairingView();
        }
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (profile != null) {
            startClient();
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        if (recording || recorder != null) {
            recording = false;
            if (recorder != null) {
                recorder.cancel();
                recorder = null;
            }
        }
        resetPttUi();
        stopClient();
    }

    private void startClient() {
        if (profile == null) {
            return;
        }
        stopClient();
        speechPlayer = new SpeechPlayer();
        setConnectionUi(false, getString(R.string.connection_connecting), R.color.muted);
        client = new CompanionClient(profile, this);
        client.start();
    }

    private void stopClient() {
        if (client != null) {
            client.stop();
            client = null;
        }
        if (speechPlayer != null) {
            speechPlayer.shutdown();
            speechPlayer = null;
        }
    }

    private void showPairingView() {
        pairingSection.setVisibility(View.VISIBLE);
        companionSection.setVisibility(View.GONE);
    }

    private void showCompanionView() {
        pairingSection.setVisibility(View.GONE);
        companionSection.setVisibility(View.VISIBLE);
        if (profile != null) {
            computerLabel.setText(profile.name);
        }
        renderAll();
    }

    private void unpair() {
        stopClient();
        SecureStore.clearProfile(this);
        profile = null;
        transcript = "";
        answer = "";
        state = "waiting_wake";
        detail = "";
        label = "";
        actions = null;
        waitProgressValue = -1;
        children = null;
        contextPercent = 0;
        contextUsed = 0;
        contextLimit = 0;
        pairingUriInput.setText("");
        showPairingView();
    }

    private void launchScan() {
        try {
            ScanOptions options = new ScanOptions();
            options.setDesiredBarcodeFormats(ScanOptions.QR_CODE);
            options.setPrompt(getString(R.string.scan_prompt));
            options.setBeepEnabled(true);
            options.setOrientationLocked(true);
            scanLauncher.launch(options);
        } catch (Exception exc) {
            Toast.makeText(this, R.string.pairing_camera_missing, Toast.LENGTH_LONG).show();
        }
    }

    private void pairFromUri(String raw) {
        try {
            PairingProfile parsed = PairingProfile.parseUri(raw);
            SecureStore.saveProfile(this, parsed);
            profile = parsed;
            pairingUriInput.setText("");
            showCompanionView();
            Toast.makeText(this, getString(R.string.pairing_success, parsed.name), Toast.LENGTH_SHORT).show();
            if (getLifecycle().getCurrentState().isAtLeast(Lifecycle.State.STARTED)) {
                startClient();
            }
        } catch (Exception exc) {
            Toast.makeText(this, R.string.pairing_invalid_qr, Toast.LENGTH_LONG).show();
        }
    }

    // --- voice / text commands ---------------------------------------------
    private boolean hasMicPermission() {
        return ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO)
                == PackageManager.PERMISSION_GRANTED;
    }

    private boolean handlePttTouch(MotionEvent event) {
        switch (event.getActionMasked()) {
            case MotionEvent.ACTION_DOWN:
                if (!hasMicPermission()) {
                    voiceHint.setText(R.string.ptt_permission_needed);
                    micPermissionLauncher.launch(Manifest.permission.RECORD_AUDIO);
                    return true;
                }
                startRecording();
                return true;
            case MotionEvent.ACTION_UP:
            case MotionEvent.ACTION_CANCEL:
                stopRecordingAndSend();
                return true;
            default:
                return false;
        }
    }

    private void startRecording() {
        if (recording || client == null) {
            return;
        }
        try {
            if (speechPlayer != null) {
                speechPlayer.clear();
            }
            recorder = new VoiceRecorder();
            recorder.start();
            recording = true;
            pttButton.setText(R.string.ptt_recording);
            voiceHint.setText(R.string.ptt_recording);
        } catch (Exception exc) {
            recording = false;
            recorder = null;
            Toast.makeText(this, getString(R.string.ptt_mic_error, exc.getMessage()), Toast.LENGTH_LONG).show();
            resetPttUi();
        }
    }

    private void stopRecordingAndSend() {
        if (!recording) {
            return;
        }
        recording = false;
        VoiceRecorder current = recorder;
        recorder = null;
        byte[] wav = null;
        try {
            if (current != null) {
                wav = current.stopAndGetWav();
            }
        } catch (Exception exc) {
            Toast.makeText(this, getString(R.string.ptt_mic_error, exc.getMessage()), Toast.LENGTH_SHORT).show();
        }
        resetPttUi();
        if (wav == null || wav.length - 44 < MIN_VOICE_PCM_BYTES) {
            Toast.makeText(this, R.string.ptt_short, Toast.LENGTH_SHORT).show();
            return;
        }
        CompanionClient currentClient = client;
        if (currentClient == null) {
            return;
        }
        voiceHint.setText(R.string.ptt_transcribing);
        currentClient.sendVoice(wav);
    }

    private void resetPttUi() {
        if (pttButton != null) {
            pttButton.setText(R.string.ptt_hold);
        }
        if (voiceHint != null) {
            voiceHint.setText(R.string.voice_hint);
        }
    }

    private void sendTextInput() {
        String text = textInput.getText().toString().trim();
        if (text.isEmpty()) {
            return;
        }
        CompanionClient current = client;
        if (current == null) {
            Toast.makeText(this, getString(R.string.command_failed, getString(R.string.connection_connecting)), Toast.LENGTH_SHORT).show();
            return;
        }
        current.sendCommand(text);
        textInput.setText("");
    }

    private void sendControl(String op) {
        CompanionClient current = client;
        if (current != null) {
            current.sendControl(op);
        }
    }

    // --- CompanionClient.Listener -----------------------------------------
    @Override
    public void onConnectionState(boolean connected, String message) {
        if (connected) {
            setConnectionUi(true, getString(R.string.connection_connected), R.color.success);
        } else {
            String reason = message == null || message.trim().isEmpty()
                    ? getString(R.string.unknown_error) : message.trim();
            setConnectionUi(false, getString(R.string.connection_disconnected, reason), R.color.warning);
        }
    }

    @Override
    public void onAuthFailed(String reason) {
        String text = getString(R.string.connection_auth_failed);
        if (reason != null && !reason.trim().isEmpty() && !"unauthorized".equalsIgnoreCase(reason.trim())) {
            text = text + " [" + reason.trim() + "]";
        }
        setConnectionUi(false, text, R.color.danger);
    }

    @Override
    public void onSnapshot(JSONObject snapshot) {
        if (snapshot == null) {
            return;
        }
        state = snapshot.optString("state", state);
        detail = snapshot.optString("detail", detail);
        label = snapshot.optString("label", label);
        transcript = snapshot.optString("transcript", transcript);
        answer = snapshot.optString("answer", answer);
        JSONObject context = snapshot.optJSONObject("context");
        if (context != null) {
            applyContext(context);
        }
        actions = snapshot.optJSONObject("actions");
        Object waitValue = snapshot.opt("wait_progress");
        waitProgressValue = (waitValue == null || waitValue == JSONObject.NULL)
                ? -1 : (int) Math.round(snapshot.optDouble("wait_progress", 0.0) * 1000.0);
        children = snapshot.optJSONArray("children");
        renderAll();
    }

    @Override
    public void onEvent(String type, JSONObject data) {
        if (data == null) {
            data = new JSONObject();
        }
        switch (type) {
            case "state":
                state = data.optString("state", state);
                detail = data.optString("detail", detail);
                label = data.optString("label", label);
                if (!"thinking".equals(state) && !"acting".equals(state)) {
                    actions = null;
                }
                if (!"listening".equals(state)) {
                    waitProgressValue = -1;
                }
                renderState();
                renderActions();
                renderWait();
                break;
            case "context":
                applyContext(data);
                renderContext();
                break;
            case "progress":
                actions = data.optJSONObject("actions");
                renderActions();
                break;
            case "wait_progress": {
                Object value = data.opt("value");
                waitProgressValue = (value == null || value == JSONObject.NULL)
                        ? -1 : (int) Math.round(data.optDouble("value", 0.0) * 1000.0);
                renderWait();
                break;
            }
            case "transcript":
                transcript = data.optString("text", "");
                renderTranscript();
                break;
            case "answer":
                answer = data.optString("text", "");
                renderAnswer();
                break;
            case "children":
                children = data.optJSONArray("sessions");
                renderChildren();
                break;
            case "speech": {
                String action = data.optString("action", "");
                if (("start".equals(action) || "stop".equals(action)) && speechPlayer != null) {
                    speechPlayer.clear();
                }
                break;
            }
            case "notification":
            case "error":
            case "compacted":
            case "context_action": {
                String text = data.optString("text", data.optString("message", ""));
                if (!text.isEmpty()) {
                    Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
                }
                break;
            }
            default:
                break;
        }
    }

    @Override
    public void onAudio(String utteranceId, int chunkIndex, byte[] wav) {
        if (speechPlayer != null) {
            speechPlayer.enqueue(wav);
        }
    }

    @Override
    public void onCommandResult(boolean ok, String error) {
        if (ok) {
            Toast.makeText(this, R.string.command_sent, Toast.LENGTH_SHORT).show();
        } else {
            String reason = error == null || error.isEmpty() ? getString(R.string.unknown_error) : error;
            Toast.makeText(this, getString(R.string.command_failed, reason), Toast.LENGTH_LONG).show();
        }
    }

    @Override
    public void onVoiceResult(boolean ok, String recognized, boolean accepted, String error) {
        if (!ok) {
            String reason = error == null || error.isEmpty() ? getString(R.string.unknown_error) : error;
            Toast.makeText(this, getString(R.string.command_failed, reason), Toast.LENGTH_LONG).show();
            resetPttUi();
            return;
        }
        if (!accepted || recognized == null || recognized.trim().isEmpty()) {
            Toast.makeText(this, R.string.ptt_no_transcript, Toast.LENGTH_SHORT).show();
            resetPttUi();
            return;
        }
        transcript = recognized.trim();
        renderTranscript();
        resetPttUi();
    }

    @Override
    public void onControlResult(String op, boolean ok) {
        if (!ok && ("clear_context".equals(op) || "compact_context".equals(op) || "cancel".equals(op))) {
            Toast.makeText(this, R.string.control_failed, Toast.LENGTH_SHORT).show();
        }
    }

    // --- rendering ---------------------------------------------------------
    private void applyContext(JSONObject context) {
        contextUsed = context.optLong("used_tokens", 0);
        contextLimit = context.optLong("limit_tokens", 0);
        double ratio = context.optDouble("ratio", 0.0);
        contextPercent = context.has("percent")
                ? context.optInt("percent", 0)
                : (int) Math.round(Math.max(0.0, Math.min(1.0, ratio)) * 100.0);
        contextPercent = Math.max(0, Math.min(100, contextPercent));
    }

    private void renderAll() {
        renderState();
        renderContext();
        renderActions();
        renderWait();
        renderChildren();
        renderTranscript();
        renderAnswer();
    }

    private void renderState() {
        String text = label == null ? "" : label.trim();
        if (text.isEmpty()) {
            text = defaultLabelForState(state);
        }
        stateLabel.setText(text);
        if (detail != null && !detail.trim().isEmpty()) {
            stateDetail.setVisibility(View.VISIBLE);
            stateDetail.setText(detail);
        } else {
            stateDetail.setVisibility(View.GONE);
        }
        setDotColor(stateDot, colorForState(state));
        pauseButton.setText("paused".equals(state) ? R.string.resume : R.string.pause);
    }

    private String defaultLabelForState(String value) {
        switch (value == null ? "" : value) {
            case "listening":
                return getString(R.string.state_listening);
            case "thinking":
                return getString(R.string.state_thinking);
            case "acting":
                return getString(R.string.state_acting);
            case "speaking":
                return getString(R.string.state_speaking);
            case "paused":
                return getString(R.string.state_paused);
            case "error":
                return getString(R.string.state_error);
            default:
                return getString(R.string.state_waiting_wake);
        }
    }

    private int colorForState(String value) {
        switch (value == null ? "" : value) {
            case "listening":
                return getColor(R.color.success);
            case "thinking":
                return getColor(R.color.warning);
            case "acting":
                return getColor(R.color.purple);
            case "speaking":
                return getColor(R.color.teal);
            case "paused":
                return Color.parseColor("#7F8C8D");
            case "error":
                return getColor(R.color.danger);
            default:
                return getColor(R.color.accent);
        }
    }

    private void renderContext() {
        contextText.setText(getString(R.string.context_label, contextPercent));
        contextProgress.setProgress(contextPercent);
        int color = contextPercent < 50
                ? getColor(R.color.success)
                : (contextPercent < 75 ? getColor(R.color.warning) : getColor(R.color.danger));
        contextProgress.setProgressTintList(android.content.res.ColorStateList.valueOf(color));
        if (contextLimit > 0) {
            contextUsage.setText(getString(R.string.context_usage, contextUsed, contextLimit));
        } else {
            contextUsage.setText("");
        }
    }

    private void renderActions() {
        if (actions == null) {
            actionsBadge.setVisibility(View.GONE);
            return;
        }
        int used = actions.optInt("used", 0);
        int total = actions.optInt("total", 0);
        actionsBadge.setText(getString(R.string.actions_label, used + "/" + total));
        actionsBadge.setVisibility(View.VISIBLE);
    }

    private void renderWait() {
        if (waitProgressValue < 0) {
            waitProgress.setVisibility(View.GONE);
        } else {
            waitProgress.setVisibility(View.VISIBLE);
            waitProgress.setProgress(Math.max(0, Math.min(1000, waitProgressValue)));
        }
    }

    private void renderChildren() {
        childContainer.removeAllViews();
        if (children == null || children.length() == 0) {
            childContainer.setVisibility(View.GONE);
            return;
        }
        childContainer.setVisibility(View.VISIBLE);
        TextView header = new TextView(this);
        header.setText(R.string.children_active);
        header.setTextColor(getColor(R.color.muted));
        header.setTextSize(12f);
        childContainer.addView(header);
        for (int i = 0; i < children.length(); i++) {
            JSONObject child = children.optJSONObject(i);
            if (child == null) {
                continue;
            }
            JSONObject activity = child.optJSONObject("activity");
            String activityLabel = activity == null ? "" : activity.optString("label", "");
            String colorText = activity == null ? "" : activity.optString("color", "");
            String name = child.optString("name", child.optString("id", ""));
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(android.view.Gravity.CENTER_VERTICAL);
            LinearLayout.LayoutParams rowParams = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT);
            rowParams.topMargin = dp(6);
            row.setLayoutParams(rowParams);
            View dot = new View(this);
            LinearLayout.LayoutParams dotParams = new LinearLayout.LayoutParams(dp(10), dp(10));
            dotParams.setMarginEnd(dp(8));
            dot.setLayoutParams(dotParams);
            int color = parseColorSafe(colorText, getColor(R.color.accent));
            setDotColor(dot, color);
            row.addView(dot);
            TextView text = new TextView(this);
            String first = activityLabel.isEmpty() ? name : activityLabel;
            text.setText(getString(R.string.child_activity, name, first));
            text.setTextColor(getColor(R.color.text));
            text.setTextSize(13f);
            row.addView(text);
            childContainer.addView(row);
        }
    }

    private void renderTranscript() {
        String text = transcript == null ? "" : transcript.trim();
        transcriptText.setText(text.isEmpty() ? "—" : text);
    }

    private void renderAnswer() {
        String text = answer == null ? "" : answer.trim();
        answerText.setText(text.isEmpty() ? getString(R.string.answer_empty) : text);
    }

    private void setConnectionUi(boolean connected, String text, int colorRes) {
        setDotColor(connectionDot, getColor(colorRes));
        connectionStatus.setText(text);
        connectionStatus.setTextColor(connected ? getColor(R.color.success) : getColor(R.color.muted));
    }

    private void setDotColor(View view, int color) {
        if (view == null) {
            return;
        }
        GradientDrawable drawable = new GradientDrawable();
        drawable.setShape(GradientDrawable.OVAL);
        drawable.setColor(color);
        view.setBackground(drawable);
    }

    private static int parseColorSafe(String value, int fallback) {
        try {
            return Color.parseColor(String.valueOf(value));
        } catch (Exception exc) {
            return fallback;
        }
    }

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
