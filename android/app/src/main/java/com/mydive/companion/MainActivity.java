package com.mydive.companion;

import android.Manifest;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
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

import org.json.JSONObject;

import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.List;
import java.util.Locale;

public final class MainActivity extends AppCompatActivity implements CompanionClient.Listener {
    private static final int MIN_VOICE_PCM_BYTES = 16000 * 2 / 5; // ~0.2 s at 16 kHz mono 16-bit
    private static final int MAX_JOURNAL_ENTRIES = 200;

    private PairingProfile profile;
    private CompanionClient client;
    private SpeechPlayer speechPlayer;
    private VoiceRecorder recorder;
    private boolean recording = false;

    private View pairingSection;
    private View mainScreen;
    private View journalScreen;
    private View childrenScreen;
    private View moreScreen;
    private EditText pairingUriInput;
    private TextView computerLabel;
    private View connectionDot;
    private TextView connectionStatus;
    private IndicatorView indicatorView;
    private ChildDotsView childDotsView;
    private TextView transcriptText;
    private TextView answerText;
    private Button pttButton;
    private TextView voiceHint;
    private EditText textInput;
    private Button answerStopButton;
    private Button answerReplayButton;
    private Button pauseButton;
    private Button cancelButton;
    private Button compactButton;
    private Button clearButton;
    private Button unpairButton;
    private Button navJournalButton;
    private Button navChildrenButton;
    private Button navMoreButton;
    private TextView contextText;
    private ProgressBar contextProgress;
    private TextView contextUsage;
    private ScrollView journalScroll;
    private LinearLayout journalContainer;
    private TextView childrenEmptyText;
    private LinearLayout childrenContainer;
    private ScrollView transcriptScroll;
    private ScrollView answerScroll;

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
    private List<ChildSessionInfo> children = new ArrayList<>();
    private final List<JournalEntry> journal = new ArrayList<>();
    private String currentScreen = "pairing";

    private static final class JournalEntry {
        final long timeMs;
        final String kind;
        final String text;

        JournalEntry(long timeMs, String kind, String text) {
            this.timeMs = timeMs;
            this.kind = kind;
            this.text = text;
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        bindViews();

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
            // Touch listener handles press-and-hold; click is a no-op for accessibility.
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

        answerStopButton.setOnClickListener(view -> {
            if (speechPlayer != null) {
                speechPlayer.stopPlayback();
            }
        });
        answerReplayButton.setOnClickListener(view -> replayAnswer());

        childDotsView.setOnClickListener(view -> showScreen("children"));
        indicatorView.setOnClickListener(view -> showScreen("more"));

        navJournalButton.setOnClickListener(view -> showScreen("journal"));
        navChildrenButton.setOnClickListener(view -> showScreen("children"));
        navMoreButton.setOnClickListener(view -> showScreen("more"));
        findViewById(R.id.journal_back_button).setOnClickListener(view -> showScreen("main"));
        findViewById(R.id.children_back_button).setOnClickListener(view -> showScreen("main"));
        findViewById(R.id.more_back_button).setOnClickListener(view -> showScreen("main"));
        findViewById(R.id.journal_clear_button).setOnClickListener(view -> {
            journal.clear();
            renderJournal();
        });

        pauseButton.setOnClickListener(view -> sendControl("toggle_pause"));
        cancelButton.setOnClickListener(view -> {
            if (speechPlayer != null) {
                speechPlayer.stopPlayback();
            }
            sendControl("cancel");
        });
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

    private void bindViews() {
        pairingSection = findViewById(R.id.pairing_section);
        mainScreen = findViewById(R.id.main_screen);
        journalScreen = findViewById(R.id.journal_screen);
        childrenScreen = findViewById(R.id.children_screen);
        moreScreen = findViewById(R.id.more_screen);
        pairingUriInput = findViewById(R.id.pairing_uri_input);
        computerLabel = findViewById(R.id.computer_label);
        connectionDot = findViewById(R.id.connection_dot);
        connectionStatus = findViewById(R.id.connection_status);
        indicatorView = findViewById(R.id.indicator_view);
        childDotsView = findViewById(R.id.child_dots_view);
        transcriptText = findViewById(R.id.transcript_text);
        answerText = findViewById(R.id.answer_text);
        pttButton = findViewById(R.id.ptt_button);
        voiceHint = findViewById(R.id.voice_hint);
        textInput = findViewById(R.id.text_input);
        answerStopButton = findViewById(R.id.answer_stop_button);
        answerReplayButton = findViewById(R.id.answer_replay_button);
        pauseButton = findViewById(R.id.pause_button);
        cancelButton = findViewById(R.id.cancel_button);
        compactButton = findViewById(R.id.compact_button);
        clearButton = findViewById(R.id.clear_button);
        unpairButton = findViewById(R.id.unpair_button);
        navJournalButton = findViewById(R.id.nav_journal_button);
        navChildrenButton = findViewById(R.id.nav_children_button);
        navMoreButton = findViewById(R.id.nav_more_button);
        contextText = findViewById(R.id.context_text);
        contextProgress = findViewById(R.id.context_progress);
        contextUsage = findViewById(R.id.context_usage);
        journalScroll = findViewById(R.id.journal_scroll);
        journalContainer = findViewById(R.id.journal_container);
        childrenEmptyText = findViewById(R.id.children_empty_text);
        childrenContainer = findViewById(R.id.children_container);
        transcriptScroll = findViewById(R.id.transcript_scroll);
        answerScroll = findViewById(R.id.answer_scroll);
    }

    @Override
    public void onBackPressed() {
        if (profile != null && !"main".equals(currentScreen)) {
            showScreen("main");
            return;
        }
        super.onBackPressed();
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
        updateAnswerControls();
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
        updateAnswerControls();
    }

    private void showPairingView() {
        showScreen("pairing");
    }

    private void showCompanionView() {
        if (profile != null) {
            computerLabel.setText(profile.name);
        }
        showScreen("main");
    }

    private void showScreen(String target) {
        String screen = target == null ? "main" : target;
        if (profile == null) {
            screen = "pairing";
        }
        pairingSection.setVisibility("pairing".equals(screen) ? View.VISIBLE : View.GONE);
        mainScreen.setVisibility("main".equals(screen) ? View.VISIBLE : View.GONE);
        journalScreen.setVisibility("journal".equals(screen) ? View.VISIBLE : View.GONE);
        childrenScreen.setVisibility("children".equals(screen) ? View.VISIBLE : View.GONE);
        moreScreen.setVisibility("more".equals(screen) ? View.VISIBLE : View.GONE);
        currentScreen = screen;
        if ("main".equals(screen)) {
            renderAll();
        } else if ("journal".equals(screen)) {
            renderJournal();
        } else if ("children".equals(screen)) {
            renderChildren();
        } else if ("more".equals(screen)) {
            renderContext();
            renderState();
        }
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
        children = new ArrayList<>();
        contextPercent = 0;
        contextUsed = 0;
        contextLimit = 0;
        journal.clear();
        pairingUriInput.setText("");
        textInput.setText("");
        renderAll();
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
                speechPlayer.stopPlayback();
            }
            recorder = new VoiceRecorder();
            recorder.start();
            recording = true;
            pttButton.setText(R.string.ptt_recording);
            pttButton.setBackgroundResource(R.drawable.bg_talk_button_recording);
            pttButton.animate().scaleX(0.95f).scaleY(0.95f).setDuration(80L).start();
            voiceHint.setText(R.string.ptt_recording_hint);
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
            pttButton.setBackgroundResource(R.drawable.bg_talk_button);
            pttButton.animate().scaleX(1f).scaleY(1f).setDuration(80L).start();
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
        applyTranscript(text, true);
    }

    private void sendControl(String op) {
        CompanionClient current = client;
        if (current != null) {
            current.sendControl(op);
        }
    }

    private void replayAnswer() {
        if (speechPlayer == null || !speechPlayer.replayLast()) {
            Toast.makeText(this, R.string.replay_unavailable, Toast.LENGTH_SHORT).show();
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
        addJournal("error", text);
    }

    @Override
    public void onSnapshot(JSONObject snapshot) {
        if (snapshot == null) {
            return;
        }
        state = snapshot.optString("state", state);
        detail = snapshot.optString("detail", detail);
        label = snapshot.optString("label", label);
        applyTranscript(snapshot.optString("transcript", transcript), true);
        applyAnswer(snapshot.optString("answer", answer), true);
        JSONObject context = snapshot.optJSONObject("context");
        if (context != null) {
            applyContext(context);
        }
        actions = snapshot.optJSONObject("actions");
        Object waitValue = snapshot.opt("wait_progress");
        waitProgressValue = (waitValue == null || waitValue == JSONObject.NULL)
                ? -1 : (int) Math.round(snapshot.optDouble("wait_progress", 0.0) * 1000.0);
        children = ChildSessionInfo.parseList(snapshot.optJSONArray("children"));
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
                applyTranscript(data.optString("text", ""), true);
                break;
            case "answer":
                applyAnswer(data.optString("text", ""), true);
                break;
            case "children":
                children = ChildSessionInfo.parseList(data.optJSONArray("sessions"));
                renderChildren();
                break;
            case "speech":
                handleSpeechEvent(data);
                break;
            case "notification":
            case "error":
            case "compacted":
            case "context_action": {
                String text = data.optString("text", data.optString("message", ""));
                if (!text.isEmpty()) {
                    String kind = "notification";
                    if ("error".equals(type)) {
                        kind = "error";
                    } else if ("compacted".equals(type) || "context_action".equals(type)) {
                        kind = "context";
                    }
                    addJournal(kind, text);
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
            speechPlayer.enqueue(utteranceId, chunkIndex, wav);
        }
        updateAnswerControls();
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
        applyTranscript(recognized.trim(), true);
        resetPttUi();
    }

    @Override
    public void onControlResult(String op, boolean ok) {
        if (!ok && ("clear_context".equals(op) || "compact_context".equals(op) || "cancel".equals(op))) {
            Toast.makeText(this, R.string.control_failed, Toast.LENGTH_SHORT).show();
        }
    }

    private void handleSpeechEvent(JSONObject data) {
        String action = data.optString("action", "");
        String utteranceId = data.optString("utterance_id", "");
        if (speechPlayer != null) {
            if ("start".equals(action)) {
                speechPlayer.beginUtterance(utteranceId);
            } else if ("end".equals(action)) {
                speechPlayer.endUtterance(utteranceId);
            } else if ("stop".equals(action)) {
                speechPlayer.stopPlayback();
            }
        }
        updateAnswerControls();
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
        updateAnswerControls();
    }

    private void renderState() {
        String text = label == null ? "" : label.trim();
        if (text.isEmpty()) {
            text = defaultLabelForState(state);
        }
        String sub = detail == null ? "" : detail.trim();
        if (!sub.isEmpty() && text.toLowerCase(Locale.getDefault()).contains(sub.toLowerCase(Locale.getDefault()))) {
            sub = "";
        }
        boolean pulsing = "listening".equals(state) || "thinking".equals(state)
                || "acting".equals(state) || "speaking".equals(state);
        indicatorView.setState(text, sub, colorForState(state), pulsing);
        indicatorView.setContentDescription(sub.isEmpty() ? text : text + ", " + sub);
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
                return Color.parseColor("#7D8A99");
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
        contextProgress.setProgressTintList(ColorStateList.valueOf(color));
        if (contextLimit > 0) {
            contextUsage.setText(getString(R.string.context_usage, contextUsed, contextLimit));
        } else {
            contextUsage.setText("");
        }
        indicatorView.setContextRatio(contextPercent / 100f);
    }

    private void renderActions() {
        if (actions == null) {
            indicatorView.setActions("");
            return;
        }
        int used = actions.optInt("used", 0);
        int total = actions.optInt("total", 0);
        indicatorView.setActions(used + "/" + total);
    }

    private void renderWait() {
        indicatorView.setWaitProgress(waitProgressValue < 0 ? -1f : waitProgressValue / 1000f);
    }

    private void renderChildren() {
        if (children == null) {
            children = new ArrayList<>();
        }
        childDotsView.setSessions(children);
        navChildrenButton.setText(children.isEmpty()
                ? getString(R.string.nav_children)
                : getString(R.string.nav_children_count, children.size()));
        childrenContainer.removeAllViews();
        if (children.isEmpty()) {
            childrenEmptyText.setVisibility(View.VISIBLE);
            return;
        }
        childrenEmptyText.setVisibility(View.GONE);
        int fallbackColor = getColor(R.color.purple);
        for (ChildSessionInfo child : children) {
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setBackgroundResource(R.drawable.bg_card);
            int pad = dp(10);
            card.setPadding(pad, dp(8), pad, dp(8));
            LinearLayout.LayoutParams cardParams = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT);
            cardParams.bottomMargin = dp(6);
            card.setLayoutParams(cardParams);

            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            View dot = new View(this);
            LinearLayout.LayoutParams dotParams = new LinearLayout.LayoutParams(dp(10), dp(10));
            dotParams.setMarginEnd(dp(8));
            dot.setLayoutParams(dotParams);
            setDotColor(dot, child.colorInt(fallbackColor));
            row.addView(dot);

            LinearLayout titleCol = new LinearLayout(this);
            titleCol.setOrientation(LinearLayout.VERTICAL);
            titleCol.setLayoutParams(new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            TextView nameView = new TextView(this);
            nameView.setText(child.name == null || child.name.trim().isEmpty() ? child.id : child.name);
            nameView.setTextColor(getColor(R.color.text));
            nameView.setTextSize(14f);
            nameView.setTypeface(null, Typeface.BOLD);
            titleCol.addView(nameView);
            if (child.role != null && !child.role.trim().isEmpty()) {
                TextView roleView = new TextView(this);
                roleView.setText(child.role);
                roleView.setTextColor(getColor(R.color.muted));
                roleView.setTextSize(11f);
                titleCol.addView(roleView);
            }
            row.addView(titleCol);

            if (child.contextPercent >= 0) {
                TextView contextView = new TextView(this);
                contextView.setText(getString(R.string.child_context, child.contextPercent));
                contextView.setTextColor(getColor(R.color.muted));
                contextView.setTextSize(11f);
                row.addView(contextView);
            }
            card.addView(row);

            String activity = child.activityLabel == null ? "" : child.activityLabel.trim();
            if (activity.isEmpty()) {
                activity = child.state == null ? "" : child.state;
            }
            if (!activity.isEmpty()) {
                TextView activityView = new TextView(this);
                activityView.setText(activity);
                activityView.setTextColor(getColor(R.color.text));
                activityView.setTextSize(12f);
                activityView.setPadding(0, dp(5), 0, 0);
                card.addView(activityView);
            }
            childrenContainer.addView(card);
        }
    }

    private void applyTranscript(String value, boolean record) {
        String clean = value == null ? "" : value.trim();
        if (clean.equals(transcript)) {
            return;
        }
        transcript = clean;
        renderTranscript();
        if (record && !clean.isEmpty()) {
            addJournal("request", clean);
        }
    }

    private void applyAnswer(String value, boolean record) {
        String clean = value == null ? "" : value.trim();
        if (clean.equals(answer)) {
            return;
        }
        answer = clean;
        renderAnswer();
        if (record && !clean.isEmpty()) {
            addJournal("answer", clean);
        }
    }

    private void renderTranscript() {
        String text = transcript == null ? "" : transcript.trim();
        transcriptText.setText(text.isEmpty() ? "—" : text);
        if (transcriptScroll != null) {
            transcriptScroll.post(() -> transcriptScroll.scrollTo(0, 0));
        }
    }

    private void renderAnswer() {
        String text = answer == null ? "" : answer.trim();
        answerText.setText(text.isEmpty() ? getString(R.string.answer_empty) : text);
        if (answerScroll != null) {
            answerScroll.post(() -> answerScroll.scrollTo(0, 0));
        }
        updateAnswerControls();
    }

    private void updateAnswerControls() {
        boolean hasPlayer = speechPlayer != null;
        boolean canReplay = hasPlayer && speechPlayer.hasReplayAudio();
        if (answerStopButton != null) {
            answerStopButton.setEnabled(hasPlayer);
            answerStopButton.setAlpha(hasPlayer ? 1f : 0.45f);
        }
        if (answerReplayButton != null) {
            answerReplayButton.setEnabled(canReplay);
            answerReplayButton.setAlpha(canReplay ? 1f : 0.45f);
        }
    }

    private void addJournal(String kind, String text) {
        String clean = text == null ? "" : text.trim();
        if (clean.isEmpty()) {
            return;
        }
        journal.add(new JournalEntry(System.currentTimeMillis(), kind, clean));
        while (journal.size() > MAX_JOURNAL_ENTRIES) {
            journal.remove(0);
        }
        if ("journal".equals(currentScreen)) {
            renderJournal();
        }
    }

    private String journalTitle(String kind) {
        switch (kind == null ? "" : kind) {
            case "request":
                return getString(R.string.journal_kind_request);
            case "answer":
                return getString(R.string.journal_kind_answer);
            case "notification":
                return getString(R.string.journal_kind_notification);
            case "error":
                return getString(R.string.journal_kind_error);
            case "context":
                return getString(R.string.journal_kind_context);
            default:
                return kind == null ? "" : kind;
        }
    }

    private int journalColor(String kind) {
        switch (kind == null ? "" : kind) {
            case "request":
                return getColor(R.color.accent);
            case "answer":
                return getColor(R.color.teal);
            case "notification":
                return getColor(R.color.warning);
            case "error":
                return getColor(R.color.danger);
            case "context":
                return getColor(R.color.purple);
            default:
                return getColor(R.color.muted);
        }
    }

    private void renderJournal() {
        if (journalContainer == null) {
            return;
        }
        journalContainer.removeAllViews();
        if (journal.isEmpty()) {
            TextView empty = new TextView(this);
            empty.setText(R.string.journal_empty);
            empty.setTextColor(getColor(R.color.muted));
            empty.setTextSize(14f);
            empty.setGravity(Gravity.CENTER);
            empty.setPadding(dp(12), dp(36), dp(12), dp(12));
            journalContainer.addView(empty);
            return;
        }
        SimpleDateFormat format = new SimpleDateFormat("HH:mm:ss", Locale.getDefault());
        for (JournalEntry entry : journal) {
            LinearLayout card = new LinearLayout(this);
            card.setOrientation(LinearLayout.VERTICAL);
            card.setBackgroundResource(R.drawable.bg_card);
            int pad = dp(10);
            card.setPadding(pad, dp(8), pad, dp(8));
            LinearLayout.LayoutParams cardParams = new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT);
            cardParams.bottomMargin = dp(6);
            card.setLayoutParams(cardParams);

            LinearLayout header = new LinearLayout(this);
            header.setOrientation(LinearLayout.HORIZONTAL);
            header.setGravity(Gravity.CENTER_VERTICAL);
            TextView kindView = new TextView(this);
            kindView.setText(journalTitle(entry.kind));
            kindView.setTextColor(journalColor(entry.kind));
            kindView.setTextSize(11f);
            kindView.setTypeface(null, Typeface.BOLD);
            header.addView(kindView, new LinearLayout.LayoutParams(
                    0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
            TextView timeView = new TextView(this);
            timeView.setText(format.format(new Date(entry.timeMs)));
            timeView.setTextColor(getColor(R.color.muted));
            timeView.setTextSize(10f);
            header.addView(timeView);
            card.addView(header);

            TextView body = new TextView(this);
            body.setText(entry.text);
            body.setTextColor(getColor(R.color.text));
            body.setTextSize(13f);
            body.setLineSpacing(0f, 1.06f);
            body.setTextIsSelectable(true);
            body.setPadding(0, dp(3), 0, 0);
            card.addView(body);
            journalContainer.addView(card);
        }
        if (journalScroll != null) {
            journalScroll.post(() -> journalScroll.fullScroll(View.FOCUS_DOWN));
        }
    }

    // --- small shared helpers ---------------------------------------------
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

    private int dp(int value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
