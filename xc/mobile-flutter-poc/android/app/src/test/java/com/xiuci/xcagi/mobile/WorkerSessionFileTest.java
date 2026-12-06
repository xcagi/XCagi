package com.xiuci.xcagi.mobile;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.junit.Assert.*;

import java.io.File;
import java.nio.file.Files;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.After;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class WorkerSessionFileTest {
    @Rule public TemporaryFolder directory = new TemporaryFolder();
    private final Object activity = new Object();

    @After public void detachActivity() { WorkerSessionFile.detach(activity); }

    @Test public void loginWhilePullIsInFlightCannotRestoreOldSessionOrNotify() throws Exception {
        File file = directory.newFile();
        Files.write(file.toPath(), "account-a cursor-3".getBytes(UTF_8));
        String initial = WorkerSessionFile.read(file);
        WorkerSessionFile.beginWrite(activity);
        try {
            assertNull(WorkerSessionFile.read(file));
            assertFalse(WorkerSessionFile.replace(file, initial, "account-a cursor-7", false));
            Files.write(file.toPath(), "account-b cursor-0".getBytes(UTF_8));
        } finally {
            WorkerSessionFile.endWrite(activity);
        }
        AtomicInteger notifications = new AtomicInteger();
        assertFalse(WorkerSessionFile.ifCurrent(file, initial, notifications::incrementAndGet));
        assertFalse(WorkerSessionFile.replace(file, initial, "account-a cursor-7", false));
        assertEquals(0, notifications.get());
        assertEquals("account-b cursor-0", WorkerSessionFile.read(file));
    }

    @Test public void concurrentWorkersCannotOverwriteTheFirstCommittedPage() throws Exception {
        File file = directory.newFile();
        String first = WorkerSessionFile.read(file);
        String second = WorkerSessionFile.read(file);
        assertTrue(WorkerSessionFile.replace(file, first, "page-8", false));
        assertFalse(WorkerSessionFile.replace(file, second, "page-4", false));
        assertEquals("page-8", WorkerSessionFile.read(file));
    }

    @Test public void probeChangesRouteOnlyWhenTheUiIsInBackground() throws Exception {
        File file = directory.newFile();
        String lan = WorkerSessionFile.read(file);
        WorkerSessionFile.setVisible(activity, true);
        assertFalse(WorkerSessionFile.replace(file, lan, "cloud cursor-0", true));
        WorkerSessionFile.setVisible(activity, false);
        assertTrue(WorkerSessionFile.replace(file, lan, "cloud cursor-0", true));
    }

    @Test public void overlappingWritesRemainProtectedUntilTheLastWriterLeaves() throws Exception {
        File file = directory.newFile();
        WorkerSessionFile.beginWrite(activity);
        WorkerSessionFile.beginWrite(activity);
        WorkerSessionFile.endWrite(activity);
        assertNull(WorkerSessionFile.read(file));
        WorkerSessionFile.detach(activity);
        assertEquals("", WorkerSessionFile.read(file));
    }
}
