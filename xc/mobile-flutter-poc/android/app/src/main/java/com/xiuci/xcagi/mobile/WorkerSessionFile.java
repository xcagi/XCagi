package com.xiuci.xcagi.mobile;

import static java.nio.charset.StandardCharsets.UTF_8;
import static java.nio.file.StandardCopyOption.ATOMIC_MOVE;
import static java.nio.file.StandardCopyOption.REPLACE_EXISTING;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

/** Serializes WorkManager commits with Flutter's read/modify/write intervals in the app process. */
final class WorkerSessionFile {
    private static final Map<Object, Integer> writers = new HashMap<>();
    private static final Set<Object> visibleActivities = new HashSet<>();

    private WorkerSessionFile() {}

    static synchronized void beginWrite(Object owner) {
        writers.merge(owner, 1, Integer::sum);
    }

    static synchronized void endWrite(Object owner) {
        writers.computeIfPresent(owner, (key, count) -> count == 1 ? null : count - 1);
    }

    static synchronized void setVisible(Object owner, boolean visible) {
        if (visible) visibleActivities.add(owner);
        else visibleActivities.remove(owner);
    }

    static synchronized void detach(Object owner) {
        writers.remove(owner);
        visibleActivities.remove(owner);
    }

    static synchronized String read(File file) throws IOException {
        if (!writers.isEmpty()) return null;
        return file.exists() ? new String(Files.readAllBytes(file.toPath()), UTF_8) : "";
    }

    static synchronized boolean ifCurrent(File file, String expected, Runnable action) throws IOException {
        if (!expected.equals(read(file))) return false;
        action.run();
        return true;
    }

    static synchronized boolean replace(File file, String expected, String next, boolean requireBackground)
            throws IOException {
        if (requireBackground && !visibleActivities.isEmpty()) return false;
        if (!expected.equals(read(file))) return false;
        File temporary = File.createTempFile("xcagi-session-", ".tmp", file.getParentFile());
        try {
            try (FileOutputStream output = new FileOutputStream(temporary)) {
                output.write(next.getBytes(UTF_8));
                output.getFD().sync();
            }
            Files.move(temporary.toPath(), file.toPath(), ATOMIC_MOVE, REPLACE_EXISTING);
            return true;
        } finally {
            Files.deleteIfExists(temporary.toPath());
        }
    }
}
