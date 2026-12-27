package com.vokativ.phoneagent.authlab;

import android.app.Activity;
import android.content.Context;
import android.content.IntentSender;

import com.google.android.gms.tasks.OnFailureListener;
import com.google.android.gms.tasks.OnSuccessListener;
import com.google.android.play.core.splitinstall.SplitInstallException;
import com.google.android.play.core.splitinstall.SplitInstallManager;
import com.google.android.play.core.splitinstall.SplitInstallManagerFactory;
import com.google.android.play.core.splitinstall.SplitInstallRequest;
import com.google.android.play.core.splitinstall.SplitInstallSessionState;
import com.google.android.play.core.splitinstall.SplitInstallStateUpdatedListener;
import com.google.android.play.core.splitinstall.model.SplitInstallErrorCode;
import com.google.android.play.core.splitinstall.model.SplitInstallSessionStatus;

import com.vokativ.phoneagent.authlab.AgentDownload.Phase;
import com.vokativ.phoneagent.authlab.AgentDownload.State;

import java.util.ArrayList;
import java.util.List;

/** {@link ModuleStore} over Google's Play Feature Delivery library. Compiled in by build.py --play only; found by name. */
final class PlayModuleStore extends ModuleStore implements SplitInstallStateUpdatedListener {
    private final SplitInstallManager manager;
    private final AgentDownload download;
    /** The session shown: the one requested here, or the one {@link #find} found. 0: none yet. */
    private int session;
    /** The session before the current request: its late answers (a cancel that finishes) are not the new one's. */
    private int previous;
    private SplitInstallSessionState last;
    private boolean cancelWanted; // asked for before Play gave the request its number
    private boolean awaiting; // startInstall has not answered: Play may not list the session yet, so "none" would be wrong

    PlayModuleStore(Context context, AgentDownload download) {
        this.manager = SplitInstallManagerFactory.create(context.getApplicationContext());
        this.download = download;
        manager.registerListener(this); // for the life of the process: the device is held and freed with the screen closed too
    }

    /** Called by name (ModuleStore.attach). Before the first unlock after a restart the app's files cannot be read, so nothing is attached then. */
    static void install(Context base) {
        android.os.UserManager user = base.getSystemService(android.os.UserManager.class);
        if (user != null && user.isUserUnlocked()) com.google.android.play.core.splitcompat.SplitCompat.install(base);
    }

    @Override void request(final List<String> splits) {
        SplitInstallRequest.Builder request = SplitInstallRequest.newBuilder();
        for (String split : splits) request.addModule(split);
        if (session != 0) previous = session;
        session = 0;
        last = null;
        cancelWanted = false;
        awaiting = true;
        download.changed(new State(Phase.WAITING, 0, 0, 0, splits));
        manager.startInstall(request.build()).addOnSuccessListener(new OnSuccessListener<Integer>() {
            @Override public void onSuccess(Integer id) {
                awaiting = false;
                if (id == 0) { download.changed(new State(Phase.INSTALLED, 0, 0, 0, splits)); return; } // Play's answer when every module is already installed
                session = id;
                if (cancelWanted) cancel();
            }
        }).addOnFailureListener(new OnFailureListener() {
            @Override public void onFailure(Exception error) {
                awaiting = false;
                int code = error instanceof SplitInstallException ? ((SplitInstallException) error).getErrorCode() : SplitInstallErrorCode.INTERNAL_ERROR;
                State failed = new State(Phase.FAILED, 0, 0, code, splits);
                if (code == SplitInstallErrorCode.ACTIVE_SESSIONS_LIMIT_EXCEEDED || code == SplitInstallErrorCode.INCOMPATIBLE_WITH_EXISTING_SESSION) find(failed);
                else download.changed(failed);
            }
        });
    }

    @Override void find() { find(null); }

    /** The running session, else {@code otherwise}, else "none". */
    private void find(final State otherwise) {
        manager.getSessionStates().addOnSuccessListener(new OnSuccessListener<List<SplitInstallSessionState>>() {
            @Override public void onSuccess(List<SplitInstallSessionState> states) {
                for (SplitInstallSessionState state : states) {
                    if (state.hasTerminalStatus()) continue;
                    session = state.sessionId();
                    onStateUpdate(state);
                    if (cancelWanted) cancel(); // a cancel asked for before startInstall answered goes to the session Play has
                    return;
                }
                nothing(otherwise);
            }
        }).addOnFailureListener(new OnFailureListener() { @Override public void onFailure(Exception error) {
            if (otherwise != null) download.changed(otherwise); else download.unknown(); // no answer is not "none"
        } });
    }

    private void nothing(State otherwise) {
        if (otherwise != null) download.changed(otherwise);
        else if (!awaiting) download.none();
    }

    @Override public void onStateUpdate(SplitInstallSessionState state) {
        if (session != 0 ? state.sessionId() != session : state.sessionId() == previous) return;
        session = state.sessionId();
        last = state;
        download.changed(new State(phase(state.status()), state.bytesDownloaded(), state.totalBytesToDownload(), state.errorCode(), new ArrayList<>(state.moduleNames())));
    }

    private static Phase phase(int status) {
        switch (status) {
            case SplitInstallSessionStatus.REQUIRES_USER_CONFIRMATION: return Phase.CONFIRM;
            case SplitInstallSessionStatus.DOWNLOADING: return Phase.DOWNLOADING;
            case SplitInstallSessionStatus.DOWNLOADED:
            case SplitInstallSessionStatus.INSTALLING: return Phase.INSTALLING;
            case SplitInstallSessionStatus.INSTALLED: return Phase.INSTALLED;
            case SplitInstallSessionStatus.FAILED: return Phase.FAILED;
            case SplitInstallSessionStatus.CANCELING: return Phase.CANCELING;
            case SplitInstallSessionStatus.CANCELED: return Phase.CANCELED;
            default: return Phase.WAITING;
        }
    }

    @Override boolean confirm(Activity activity, int requestCode) {
        try {
            return last != null && manager.startConfirmationDialogForResult(last, activity, requestCode);
        } catch (IntentSender.SendIntentException gone) {
            return false;
        }
    }

    @Override void cancel() {
        cancelWanted = session == 0;
        if (cancelWanted) return;
        manager.cancelInstall(session).addOnFailureListener(new OnFailureListener() { @Override public void onFailure(Exception error) { find(); } }); // too late to cancel: show what it does
    }
}
