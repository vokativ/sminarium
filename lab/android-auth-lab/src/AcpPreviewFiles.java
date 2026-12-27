package com.vokativ.phoneagent.authlab;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * The files of a task's folder for the page being drawn for the phone ({@link AcpPreview.Source}), every one opened by {@link AcpWorkFiles#openAt}, the open GET .../file uses: the path is
 * made of plain segments, no component is a link, the file is opened with O_NOFOLLOW and checked on the descriptor (a regular file of one link, the device and inode the check saw,
 * the kernel's name for it under the kernel's name for the folder). The bytes are then read from that descriptor and no other, so a path changed after the check changes nothing the
 * page gets, and the one descriptor is closed with the stream it feeds (or by {@link #close} when the call ends).
 */
final class AcpPreviewFiles implements AcpPreview.Source.Files {
    private static final Runnable NOTHING = new Runnable() { @Override public void run() { } };

    private final AcpWorkFiles.Pinned folder;
    private final Set<AcpWorkFiles.Opened> open = new HashSet<AcpWorkFiles.Opened>();
    private boolean closed;

    private AcpPreviewFiles(AcpWorkFiles.Pinned folder) { this.folder = folder; }

    /**
     * Opens the page {@code relative} of the folder {@code work} (a refusal is an IOException, the broker's 404; a page over {@link AcpPreview#MAX_PAGE_BYTES} is Failed TOO_LARGE, the
     * size read from the descriptor the bytes come from) and reads it whole from that descriptor. The caller closes the source when the call is over.
     */
    static AcpPreview.Source pin(File work, String relative) throws IOException, AcpPreview.Failed {
        AcpWorkFiles.Pinned folder = AcpWorkFiles.pin(work); // the folder this call is about, held: the page's open and every later open go through it (see AcpWorkFiles.Pinned)
        AcpPreviewFiles files = new AcpPreviewFiles(folder);
        byte[] page;
        try {
            AcpWorkFiles.Opened opened = folder.open(relative, NOTHING);
            try {
                if (opened.length() > AcpPreview.MAX_PAGE_BYTES) throw new AcpPreview.Failed(AcpPreview.Why.TOO_LARGE, "the page file is over " + (AcpPreview.MAX_PAGE_BYTES >> 20) + " MiB");
                page = opened.head((int) AcpPreview.MAX_PAGE_BYTES);
            } finally {
                opened.close();
            }
        } catch (IOException | AcpPreview.Failed | RuntimeException refused) {
            files.close();
            throw refused;
        }
        return new AcpPreview.Source(work.getName(), relative, page, files);
    }

    /** No size cap beyond the file's own size at the open (the bytes read are never more): the call's time limit bounds the reading. */
    @Override public InputStream open(String name) throws IOException {
        final AcpWorkFiles.Opened[] self = new AcpWorkFiles.Opened[1];
        synchronized (this) { if (closed) throw new AcpWorkFiles.Refused("over"); }
        AcpWorkFiles.Opened opened = folder.open(name, new Runnable() {
            @Override public void run() { synchronized (AcpPreviewFiles.this) { open.remove(self[0]); } }
        });
        self[0] = opened;
        boolean keep;
        synchronized (this) { keep = !closed; if (keep) open.add(opened); }
        if (!keep) { opened.close(); throw new AcpWorkFiles.Refused("over"); }
        return opened.asStream();
    }

    @Override public void close() {
        List<AcpWorkFiles.Opened> rest;
        synchronized (this) { closed = true; rest = new ArrayList<AcpWorkFiles.Opened>(open); open.clear(); }
        for (AcpWorkFiles.Opened opened : rest) opened.close();
        folder.close();
    }
}
