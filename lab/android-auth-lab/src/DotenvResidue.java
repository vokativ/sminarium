package com.vokativ.phoneagent.authlab;

import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.HashSet;
import java.util.Set;

/**
 * What to do with a python-dotenv temporary file (Vibe's ".env" writer, ".vibe/.tmp_*") that an interrupted write left next to the
 * credential file. The decision is pure, so the workstation tests run it; Vault applies it (the files, the vault and the notes).
 *
 * The writer puts the whole new content into the temporary file and then renames it over ".env". So a leftover is one of: empty (killed
 * before the write), complete and newer than ".env" (killed between the flush and the rename: the only copy of the new key), complete and
 * older (a later write finished), or a fragment. A fragment is told from a complete file by its end: the content is written in one piece
 * and every line ends with a line feed, so a file that does not end with one never held a whole write.
 * The leftover is never kept as plaintext: it becomes the credential file (the rename the writer did not get to make, so the vault seals
 * it as the new generation), or it is deleted once the vault's sealed copy exists, or nothing is changed and the caller reports it as unresolved.
 */
final class DotenvResidue {
    private DotenvResidue() {}

    enum Verdict {
        /** Nothing in it: delete, no sealed copy needed. */
        EMPTY,
        /** Rename it over the credential file; the seal then holds its content. */
        PROMOTE,
        /** Delete it after the sealed copy exists: it repeats the credential file, is older than it, or is a fragment of a write that never finished. */
        DISCARD_AFTER_SEAL,
        /** Nothing can be established: leave it, report it as unresolved. */
        UNRESOLVED
    }

    /** True if the bytes hold nothing but white space. */
    static boolean empty(byte[] bytes) {
        for (byte b : bytes) if (b != ' ' && b != '\t' && b != '\n' && b != '\r') return false;
        return true;
    }

    /** True if the bytes are valid UTF-8 ending with a line feed, with at least one KEY=value line: a whole write of python-dotenv. */
    static boolean complete(byte[] bytes) {
        if (bytes.length == 0 || bytes[bytes.length - 1] != '\n') return false;
        String text;
        try {
            text = StandardCharsets.UTF_8.newDecoder().onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(bytes)).toString();
        } catch (CharacterCodingException notText) {
            return false;
        }
        for (String line : text.split("\n", -1)) if (assignment(line)) return true;
        return false;
    }

    private static boolean assignment(String line) {
        String trimmed = line.trim();
        if (trimmed.startsWith("export ")) trimmed = trimmed.substring(7).trim();
        int equals = trimmed.indexOf('=');
        return equals > 0 && !trimmed.startsWith("#") && trimmed.substring(0, equals).trim().matches("[A-Za-z_][A-Za-z0-9_.-]*");
    }

    /**
     * True if every non-blank line of temp is a line of held (compared as lines, line ends ignored), a last line without a line feed
     * counting if it is the start of one: the sealed copy holds the same key. An empty or blank temp is covered by anything.
     */
    static boolean covered(byte[] temp, byte[] held) {
        Set<String> lines = new HashSet<>();
        String heldText = new String(held, StandardCharsets.UTF_8);
        for (String line : heldText.split("\n", -1)) lines.add(stripped(line));
        String text = new String(temp, StandardCharsets.UTF_8);
        String[] parts = text.split("\n", -1);
        for (int i = 0; i < parts.length; i++) {
            String line = stripped(parts[i]);
            if (line.isEmpty() || lines.contains(line)) continue;
            boolean unfinished = i == parts.length - 1; // no line feed after it
            boolean prefix = false;
            if (unfinished) for (String other : lines) if (other.startsWith(line)) { prefix = true; break; }
            if (!prefix) return false;
        }
        return true;
    }

    private static String stripped(String line) {
        return line.endsWith("\r") ? line.substring(0, line.length() - 1) : line;
    }

    /**
     * The verdict for a leftover while the credential file is not sealed (the seal is about to take it).
     * @param temp the leftover's bytes
     * @param tempTime its modification time (ms)
     * @param env the credential file's bytes, or null if there is none
     * @param envTime its modification time (ms), ignored without env
     */
    static Verdict decide(byte[] temp, long tempTime, byte[] env, long envTime) {
        if (empty(temp)) return Verdict.EMPTY;
        if (env != null && Arrays.equals(temp, env)) return Verdict.DISCARD_AFTER_SEAL;
        if (complete(temp)) {
            if (env == null || tempTime > envTime) return Verdict.PROMOTE;
            // Older than the credential file: a later write finished and replaced it. The same time, other content: no telling which is newer.
            return tempTime < envTime ? Verdict.DISCARD_AFTER_SEAL : Verdict.UNRESOLVED;
        }
        // A fragment never became the credential file; there has to be a credential file (so a sealed copy) for it to be disposable.
        return env != null ? Verdict.DISCARD_AFTER_SEAL : Verdict.UNRESOLVED;
    }

    /** The verdict for a leftover while the vault already holds the sealed copy held: removable only if the copy holds the same key. */
    static Verdict decideSealed(byte[] temp, byte[] held) {
        if (empty(temp)) return Verdict.EMPTY;
        return held != null && covered(temp, held) ? Verdict.DISCARD_AFTER_SEAL : Verdict.UNRESOLVED;
    }
}
