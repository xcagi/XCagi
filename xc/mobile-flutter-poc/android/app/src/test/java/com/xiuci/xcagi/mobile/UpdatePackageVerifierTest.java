package com.xiuci.xcagi.mobile;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.junit.Assert.*;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.file.Files;
import java.util.zip.CRC32;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;
import org.junit.Rule;
import org.junit.Test;
import org.junit.rules.TemporaryFolder;

public class UpdatePackageVerifierTest {
    @Rule public TemporaryFolder directory = new TemporaryFolder();

    @Test public void validArchiveWithMatchingSizePasses() throws Exception {
        File apk = createArchive(false);
        UpdatePackageVerifier.verifyArchiveBytes(apk, apk.length());
        UpdatePackageVerifier.verifyArchiveBytes(apk, 0L);
    }

    @Test public void rejectsSizeMismatchEvenWhenZipLooksReadable() throws Exception {
        File apk = createArchive(true);
        try {
            UpdatePackageVerifier.verifyArchiveBytes(apk, apk.length() + 65536L);
            fail("expected size mismatch rejection");
        } catch (IOException e) {
            assertTrue(e.getMessage().contains("下载文件不完整"));
        }
    }

    @Test public void rejectsTruncatedArchive() throws Exception {
        File apk = createArchive(false);
        long fullSize = apk.length();
        try (RandomAccessFile raf = new RandomAccessFile(apk, "rw")) {
            raf.setLength(fullSize - 25);
        }
        try {
            UpdatePackageVerifier.verifyArchiveBytes(apk, 0L);
            fail("expected truncated archive rejection");
        } catch (IOException e) {
            assertTrue(e.getMessage().contains("损坏") || e.getMessage().contains("不完整"));
        }
    }

    @Test public void rejectsBitRotatedPayloadWithUnchangedFileSize() throws Exception {
        File apk = createArchive(true);
        long originalSize = apk.length();
        long offset = findStoredEntryPayloadOffset(apk);
        try (RandomAccessFile raf = new RandomAccessFile(apk, "rw")) {
            raf.seek(offset + 40);
            int b = raf.read();
            raf.seek(offset + 40);
            raf.write(b ^ 0x5A);
        }
        assertEquals(originalSize, apk.length());
        try {
            UpdatePackageVerifier.verifyArchiveBytes(apk, originalSize);
            fail("expected corrupted payload rejection");
        } catch (IOException e) {
            assertTrue(e.getMessage().contains("已损坏"));
        }
    }

    @Test public void rejectsEmptyFile() throws Exception {
        File empty = directory.newFile("empty.apk");
        try {
            UpdatePackageVerifier.verifyArchiveBytes(empty, 0L);
            fail("expected empty file rejection");
        } catch (IOException e) {
            assertTrue(e.getMessage().contains("为空"));
        }
    }

    private File createArchive(boolean stored) throws IOException {
        File file = directory.newFile(stored ? "stored.apk" : "deflated.apk");
        byte[] payload = new byte[8192];
        for (int i = 0; i < payload.length; i++) payload[i] = (byte) (i % 251);
        try (ZipOutputStream out = new ZipOutputStream(Files.newOutputStream(file.toPath()))) {
            out.putNextEntry(new ZipEntry("AndroidManifest.xml"));
            out.write("manifest-bytes".getBytes(UTF_8));
            out.closeEntry();

            ZipEntry entry = new ZipEntry("lib/arm64-v8a/libtest.so");
            if (stored) {
                CRC32 crc = new CRC32();
                crc.update(payload);
                entry.setMethod(ZipEntry.STORED);
                entry.setSize(payload.length);
                entry.setCompressedSize(payload.length);
                entry.setCrc(crc.getValue());
            }
            out.putNextEntry(entry);
            out.write(payload);
            out.closeEntry();
        }
        return file;
    }

    private long findStoredEntryPayloadOffset(File apk) throws IOException {
        byte[] bytes = Files.readAllBytes(apk.toPath());
        for (int i = 0; i + 30 < bytes.length; i++) {
            int sig = (bytes[i] & 0xff) | ((bytes[i + 1] & 0xff) << 8)
                | ((bytes[i + 2] & 0xff) << 16) | ((bytes[i + 3] & 0xff) << 24);
            if (sig != 0x04034b50) continue;
            int method = (bytes[i + 8] & 0xff) | ((bytes[i + 9] & 0xff) << 8);
            int nameLen = (bytes[i + 26] & 0xff) | ((bytes[i + 27] & 0xff) << 8);
            int extraLen = (bytes[i + 28] & 0xff) | ((bytes[i + 29] & 0xff) << 8);
            String name = new String(bytes, i + 30, nameLen, UTF_8);
            if (method == 0 && name.equals("lib/arm64-v8a/libtest.so")) {
                return i + 30L + nameLen + extraLen;
            }
        }
        throw new IllegalStateException("stored payload local header not found");
    }
}
