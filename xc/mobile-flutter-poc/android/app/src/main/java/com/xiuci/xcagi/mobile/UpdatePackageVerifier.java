package com.xiuci.xcagi.mobile;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.util.Enumeration;
import java.util.zip.CRC32;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/** Verifies downloaded APK size and full ZIP entry integrity before launching the system installer. */
public final class UpdatePackageVerifier {
    private UpdatePackageVerifier() {}

    public static void verifyArchiveBytes(File apk, long expectedSize) throws IOException {
        if (apk == null || !apk.isFile() || apk.length() == 0L) {
            throw new IOException("下载文件为空，请重新下载");
        }
        long actualSize = apk.length();
        if (expectedSize > 0L && actualSize != expectedSize) {
            throw new IOException(
                "下载文件不完整（" + actualSize + "/" + expectedSize + " 字节），请重新下载");
        }
        try (ZipFile zip = new ZipFile(apk)) {
            Enumeration<? extends ZipEntry> entries = zip.entries();
            byte[] buffer = new byte[64 * 1024];
            int fileCount = 0;
            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();
                if (entry.isDirectory()) {
                    continue;
                }
                fileCount++;
                CRC32 crc = new CRC32();
                long readBytes = 0L;
                try (InputStream input = zip.getInputStream(entry)) {
                    int read;
                    while ((read = input.read(buffer)) != -1) {
                        crc.update(buffer, 0, read);
                        readBytes += read;
                    }
                }
                if (crc.getValue() != entry.getCrc() ||
                        (entry.getSize() >= 0L && readBytes != entry.getSize())) {
                    throw new IOException("安装包内容已损坏（条目校验不一致），请重新下载");
                }
            }
            if (fileCount == 0) {
                throw new IOException("安装包内容为空，请重新下载");
            }
        } catch (IOException e) {
            if (e.getMessage() != null && e.getMessage().contains("请重新下载")) {
                throw e;
            }
            throw new IOException("安装包内容已损坏（完整性校验未通过），请重新下载", e);
        } catch (RuntimeException e) {
            throw new IOException("安装包内容已损坏（完整性校验未通过），请重新下载", e);
        }
    }
}
