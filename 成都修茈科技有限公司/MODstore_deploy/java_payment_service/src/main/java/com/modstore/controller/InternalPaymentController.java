package com.modstore.controller;

import com.modstore.model.Order;
import com.modstore.model.Transaction;
import com.modstore.model.User;
import com.modstore.model.Wallet;
import com.modstore.repository.TransactionRepository;
import com.modstore.repository.UserRepository;
import com.modstore.repository.WalletRepository;
import com.modstore.service.AlipayService;
import com.modstore.service.OrderService;
import com.modstore.service.WalletService;
import com.modstore.service.WechatPayService;
import com.modstore.util.MoneyUtils;
import lombok.RequiredArgsConstructor;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.data.domain.Page;
import org.springframework.data.domain.PageRequest;
import org.springframework.data.domain.Sort;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.UUID;

/**
 * Service-to-service payment reads for CS/CRM (FHD 客服到款核对).
 * Not exposed to browsers; requires {@code X-Internal-Api-Key}.
 */
@RestController
@RequestMapping("/api/internal/payment")
@RequiredArgsConstructor
public class InternalPaymentController {

    private static final ZoneId BUSINESS_ZONE = ZoneId.of("Asia/Shanghai");

    private final UserRepository userRepository;
    private final OrderService orderService;
    private final AlipayService alipayService;
    private final WechatPayService wechatPayService;
    private final WalletService walletService;
    private final WalletRepository walletRepository;
    private final TransactionRepository transactionRepository;

    @Value("${modstore.internal-api-key:}")
    private String internalApiKey;

    @Value("${modstore.deploy-tier:local}")
    private String deployTier;

    @Value("${alipay.debug:false}")
    private boolean alipayDebug;

    @Value("${payment.public-origin:}")
    private String publicOrigin;

    @Value("${payment.market-prefix:/market}")
    private String marketPrefix;

    /** Create a real provider order for an accepted post-delivery quote. */
    @PostMapping("/custom-delivery-checkout")
    public Map<String, Object> customDeliveryCheckout(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestBody Map<String, Object> request
    ) {
        requireInternalKey(key);
        long userId;
        try {
            userId = Long.parseLong(String.valueOf(request.getOrDefault("user_id", "0")));
        } catch (NumberFormatException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "user_id invalid");
        }
        User user = userRepository.findById(userId)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "user not found"));
        String ticketNo = String.valueOf(request.getOrDefault("ticket_no", "")).trim();
        if (!ticketNo.matches("CD[A-Za-z0-9_-]{8,48}")) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "ticket_no invalid");
        }
        BigDecimal amount;
        try {
            amount = MoneyUtils.parse(request.get("total_amount"));
        } catch (RuntimeException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "total_amount invalid");
        }
        if (amount.compareTo(BigDecimal.ZERO) <= 0) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "total_amount must be positive");
        }
        String subject = String.valueOf(
                request.getOrDefault("subject", "定制交付新增开发 " + ticketNo)
        ).trim();
        if (subject.isBlank()) {
            subject = "定制交付新增开发 " + ticketNo;
        }
        if (subject.length() > 256) {
            subject = subject.substring(0, 256);
        }
        String payChannel = String.valueOf(request.getOrDefault("pay_channel", "alipay"))
                .trim().toLowerCase();
        if (!"alipay".equals(payChannel) && !"wechat".equals(payChannel)) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "pay_channel invalid");
        }

        String outTradeNo = "CDP" + System.currentTimeMillis() + userId
                + UUID.randomUUID().toString().substring(0, 6);
        Order order = orderService.createOrder(
                user,
                outTradeNo,
                subject,
                amount,
                "custom_delivery",
                null,
                null,
                "cdp-" + UUID.randomUUID()
        );
        Map<String, Object> payResult;
        if ("wechat".equals(payChannel)) {
            if (!wechatPayService.configured()) {
                orderService.updateOrderStatus(outTradeNo, "failed", null, null, null);
                throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "wechat not configured");
            }
            payResult = wechatPayService.createNativePay(outTradeNo, subject, amount);
        } else {
            payResult = alipayService.createPagePay(
                    outTradeNo,
                    subject,
                    amount,
                    checkoutReturnUrl(outTradeNo)
            );
        }
        if (!Boolean.TRUE.equals(payResult.get("ok"))) {
            orderService.updateOrderStatus(outTradeNo, "failed", null, null, null);
            String message = String.valueOf(payResult.getOrDefault("message", "payment provider failed"));
            throw new ResponseStatusException(HttpStatus.BAD_GATEWAY, message);
        }
        orderService.updatePaymentMetadata(
                order.getOutTradeNo(),
                String.valueOf(payResult.getOrDefault("type", payChannel)),
                payResult.get("qr_code") == null ? null : String.valueOf(payResult.get("qr_code"))
        );
        Map<String, Object> result = new HashMap<>();
        result.put("ok", true);
        result.put("source", "java_postgresql");
        result.put("order_id", outTradeNo);
        result.put("order_kind", "custom_delivery");
        result.put("ticket_no", ticketNo);
        result.put("type", String.valueOf(payResult.getOrDefault("type", payChannel)));
        result.put("redirect_url", String.valueOf(payResult.getOrDefault("redirect_url", "")));
        result.put("qr_code", String.valueOf(payResult.getOrDefault("qr_code", "")));
        result.put("subject", subject);
        result.put("total_amount", amount.toPlainString());
        result.put("checkout_path", normalizedMarketPrefix() + "/checkout/" + outTradeNo);
        return result;
    }

    @GetMapping("/user-orders")
    public Map<String, Object> userOrders(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestParam(name = "user_id") long userId,
            @RequestParam(required = false) String status,
            @RequestParam(defaultValue = "50") int limit,
            @RequestParam(defaultValue = "0") int offset
    ) {
        requireInternalKey(key);
        User user = userRepository.findById(userId)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "user not found"));
        String normalized = normalizeStatus(status);
        int safeLimit = Math.min(Math.max(limit, 1), 100);
        int safeOffset = Math.max(offset, 0);
        List<Order> orders = orderService.findByUser(user, normalized, safeLimit, safeOffset);
        long total = orderService.countByUser(user, normalized);
        List<Map<String, Object>> rows = orders.stream().map(this::orderToMap).toList();
        return Map.of(
                "ok", true,
                "source", "java_postgresql",
                "user_id", userId,
                "orders", rows,
                "total", total
        );
    }

    /**
     * Minimal, paged payment proof for the founder customer-value ledger.
     *
     * Only the numeric account owner and immutable enterprise subject cross
     * this service boundary; buyer id, wallet balance and credentials do not.
     * A row is emitted only after the Java-owned order reached
     * {@code paid}; the existing provider transaction id and payment channel
     * are retained so the Python side can continue to fail closed.
     */
    @GetMapping("/value-evidence")
    public Map<String, Object> valueEvidence(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestParam(name = "window_days", defaultValue = "90") int windowDays,
            @RequestParam(defaultValue = "1000") int limit,
            @RequestParam(defaultValue = "0") int offset
    ) {
        requireInternalKey(key);
        int safeDays = Math.min(Math.max(windowDays, 1), 3650);
        int safeLimit = Math.min(Math.max(limit, 1), 1000);
        int safeOffset = Math.max(offset, 0);
        LocalDateTime since = LocalDateTime.now(BUSINESS_ZONE).minusDays(safeDays);
        List<Order> orders = orderService.findPaidValueEvidenceSince(
                since,
                safeLimit,
                safeOffset
        );
        long total = orderService.countPaidValueEvidenceSince(since);
        List<Map<String, Object>> rows = orders.stream()
                .map(this::orderToValueEvidenceMap)
                .toList();
        return Map.of(
                "ok", true,
                "source", "java_postgresql",
                "environment", normalizedDeployTier(),
                "window_days", safeDays,
                "limit", safeLimit,
                "offset", safeOffset,
                "total", total,
                "orders", rows
        );
    }

    /** Freeze the legal entity used by all subsequently created payment orders. */
    @PostMapping("/enterprise-identities")
    public Map<String, Object> freezeEnterpriseIdentity(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestBody Map<String, Object> request
    ) {
        requireInternalKey(key);
        long userId;
        long verifierUserId;
        try {
            userId = Long.parseLong(String.valueOf(request.getOrDefault("user_id", "0")));
            verifierUserId = Long.parseLong(
                    String.valueOf(request.getOrDefault("verified_by_user_id", "0"))
            );
        } catch (NumberFormatException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "identity user ids invalid");
        }
        if (userId <= 0 || verifierUserId <= 0 || userId == verifierUserId) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "identity user ids invalid");
        }
        String subjectId = String.valueOf(
                request.getOrDefault("enterprise_subject_id", "")
        ).trim();
        String legalName = String.valueOf(request.getOrDefault("legal_name", "")).trim();
        String digest = String.valueOf(
                request.getOrDefault("verification_sha256", "")
        ).trim().toLowerCase();
        if (subjectId.length() < 4 || subjectId.length() > 128
                || legalName.length() < 2 || legalName.length() > 256
                || !digest.matches("[0-9a-f]{64}")) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "enterprise identity invalid");
        }
        User target = userRepository.findById(userId)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "user not found"));
        String existingSubject = target.getEnterpriseSubjectId() == null
                ? "" : target.getEnterpriseSubjectId();
        String existingName = target.getEnterpriseLegalName() == null
                ? "" : target.getEnterpriseLegalName();
        String existingDigest = target.getEnterpriseVerificationSha256() == null
                ? "" : target.getEnterpriseVerificationSha256().toLowerCase();
        boolean hasExisting = !existingSubject.isBlank()
                || !existingName.isBlank()
                || !existingDigest.isBlank();
        if (hasExisting && !(existingSubject.equals(subjectId)
                && existingName.equals(legalName)
                && existingDigest.equals(digest))) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, "enterprise identity already frozen");
        }
        if (!hasExisting) {
            target.setEnterpriseSubjectId(subjectId);
            target.setEnterpriseLegalName(legalName);
            target.setEnterpriseVerificationSha256(digest);
            target.setEnterpriseVerifiedAt(LocalDateTime.now(BUSINESS_ZONE));
            target.setEnterpriseVerifiedByUserId(verifierUserId);
        }
        target.setEnterprise(true);
        userRepository.save(target);
        return Map.of(
                "ok", true,
                "source", "java_postgresql",
                "user_id", userId,
                "enterprise_subject_id", subjectId,
                "frozen", true
        );
    }

    /**
     * 管理员给指定用户加款。写入 Java 钱包，模型预授权读的是这一本。
     */
    @PostMapping("/wallet/credit")
    public Map<String, Object> creditWallet(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestBody Map<String, Object> body
    ) {
        requireInternalKey(key);
        long userId;
        try {
            userId = Long.parseLong(String.valueOf(body.getOrDefault("user_id", "0")));
        } catch (NumberFormatException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "user_id invalid");
        }
        User user = userRepository.findById(userId)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "用户不存在"));
        BigDecimal amount;
        try {
            amount = MoneyUtils.parse(body.get("amount"));
        } catch (RuntimeException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "加款金额无效");
        }
        if (amount.compareTo(BigDecimal.ZERO) <= 0) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "加款金额必须大于 0");
        }
        String description = String.valueOf(body.getOrDefault("description", "后台加款")).trim();
        if (description.isEmpty() || "null".equals(description)) {
            description = "后台加款";
        }
        if (description.length() > 500) {
            description = description.substring(0, 500);
        }
        String idempotencyKey = String.valueOf(body.getOrDefault("idempotency_key", "")).trim();
        if (idempotencyKey.isEmpty() || "null".equals(idempotencyKey)) {
            idempotencyKey = "admin_credit:" + userId + ":" + UUID.randomUUID().toString().replace("-", "");
        }
        if (idempotencyKey.length() > 128) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, "idempotency_key 过长");
        }
        Transaction txn;
        try {
            txn = walletService.credit(
                    user, amount, "admin_credit", description, null, null, null, idempotencyKey
            );
        } catch (IllegalArgumentException exception) {
            throw new ResponseStatusException(HttpStatus.BAD_REQUEST, exception.getMessage());
        } catch (IllegalStateException exception) {
            throw new ResponseStatusException(HttpStatus.CONFLICT, exception.getMessage());
        }
        String balance = txn.getBalanceAfter().setScale(2, RoundingMode.HALF_UP).toPlainString();
        Map<String, Object> result = new HashMap<>();
        result.put("ok", true);
        result.put("source", "java_postgresql");
        result.put("user_id", txn.getUser().getId());
        result.put("amount", txn.getAmount().setScale(2, RoundingMode.HALF_UP).toPlainString());
        result.put("idempotency_key", txn.getIdempotencyKey());
        result.put("transaction_id", txn.getId());
        result.put("status", txn.getStatus());
        result.put("balance", balance);
        result.put("new_balance", balance);
        return result;
    }

    @GetMapping("/wallets")
    @Transactional(readOnly = true)
    public Map<String, Object> wallets(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestParam(defaultValue = "100") int limit,
            @RequestParam(defaultValue = "0") int offset
    ) {
        requireInternalKey(key);
        int size = Math.max(1, Math.min(limit, 500));
        int off = Math.max(offset, 0);
        Page<User> page = userRepository.findAll(new PageRequest(
                off / size,
                size,
                Sort.by(Sort.Direction.DESC, "createdAt").and(Sort.by(Sort.Direction.DESC, "id"))
        ) { @Override public long getOffset() { return off; } });
        List<Map<String, Object>> items = new ArrayList<>();
        for (User account : page.getContent()) {
            Optional<Wallet> wallet = walletRepository.findByUserId(account.getId());
            Map<String, Object> row = new HashMap<>();
            row.put("id", wallet.map(Wallet::getId).orElse(null));
            row.put("user_id", account.getId());
            row.put("balance", wallet.map(Wallet::getBalance).orElse(BigDecimal.ZERO));
            row.put("updated_at", wallet.map(item -> item.getUpdatedAt() == null ? "" : item.getUpdatedAt().toString()).orElse(""));
            items.add(row);
        }
        Map<String, Object> result = new HashMap<>();
        result.put("ok", true);
        result.put("source", "java_postgresql");
        result.put("items", items);
        result.put("total", page.getTotalElements());
        return result;
    }

    @GetMapping("/transactions")
    @Transactional(readOnly = true)
    public Map<String, Object> transactions(
            @RequestHeader(value = "X-Internal-Api-Key", required = false) String key,
            @RequestParam(defaultValue = "100") int limit,
            @RequestParam(defaultValue = "0") int offset
    ) {
        requireInternalKey(key);
        int size = Math.max(1, Math.min(limit, 500));
        int off = Math.max(offset, 0);
        Page<Transaction> page = transactionRepository.findAll(new PageRequest(
                off / size,
                size,
                Sort.by(Sort.Direction.DESC, "createdAt").and(Sort.by(Sort.Direction.DESC, "id"))
        ) { @Override public long getOffset() { return off; } });
        List<Map<String, Object>> items = new ArrayList<>();
        for (Transaction txn : page.getContent()) {
            Map<String, Object> row = new HashMap<>();
            row.put("id", txn.getId());
            row.put("user_id", txn.getUser() == null ? null : txn.getUser().getId());
            row.put("amount", txn.getAmount());
            row.put("txn_type", txn.getTransactionType());
            row.put("status", txn.getStatus());
            row.put("description", txn.getDescription());
            row.put("created_at", txn.getCreatedAt() == null ? "" : txn.getCreatedAt().toString());
            items.add(row);
        }
        Map<String, Object> result = new HashMap<>();
        result.put("ok", true);
        result.put("source", "java_postgresql");
        result.put("items", items);
        result.put("total", page.getTotalElements());
        return result;
    }

    void requireInternalKey(String key) {
        String expected = internalApiKey == null ? "" : internalApiKey.trim();
        if (expected.isEmpty()) {
            throw new ResponseStatusException(HttpStatus.SERVICE_UNAVAILABLE, "internal api not configured");
        }
        String got = key == null ? "" : key.trim();
        if (!MessageDigest.isEqual(
                expected.getBytes(StandardCharsets.UTF_8),
                got.getBytes(StandardCharsets.UTF_8)
        )) {
            throw new ResponseStatusException(HttpStatus.FORBIDDEN, "invalid internal api key");
        }
    }

    private static String normalizeStatus(String status) {
        if (status == null || status.isBlank()) {
            return null;
        }
        return status.trim().toLowerCase();
    }

    private String checkoutReturnUrl(String outTradeNo) {
        String origin = publicOrigin == null ? "" : publicOrigin.trim();
        while (origin.endsWith("/")) {
            origin = origin.substring(0, origin.length() - 1);
        }
        return origin + normalizedMarketPrefix() + "/checkout/" + outTradeNo;
    }

    private String normalizedMarketPrefix() {
        String prefix = marketPrefix == null ? "/market" : marketPrefix.trim();
        if (!prefix.startsWith("/")) {
            prefix = "/" + prefix;
        }
        while (prefix.endsWith("/") && prefix.length() > 1) {
            prefix = prefix.substring(0, prefix.length() - 1);
        }
        return prefix;
    }

    private void addSettlementEvidence(Order order, Map<String, Object> row) {
        row.put("user_id", order.getUser() == null ? 0 : order.getUser().getId());
        row.put("refund_status", order.getRefundStatus());
        row.put("refunded_amount", order.getRefundedAmount() == null ? null : order.getRefundedAmount().toPlainString());
    }

    private Map<String, Object> orderToMap(Order order) {
        Map<String, Object> row = new HashMap<>();
        row.put("out_trade_no", order.getOutTradeNo());
        addSettlementEvidence(order, row);
        row.put("trade_no", order.getTradeNo());
        row.put("status", order.getStatus());
        row.put("subject", order.getSubject());
        row.put("total_amount", order.getTotalAmount() == null ? "0.00" : order.getTotalAmount().toPlainString());
        row.put("order_kind", order.getOrderKind());
        row.put("plan_id", order.getPlanId() == null ? "" : order.getPlanId());
        row.put("item_id", order.getItemId() == null ? 0 : order.getItemId());
        row.put("paid_at", order.getPaidAt());
        row.put("created_at", order.getCreatedAt());
        row.put("pay_type", order.getPayType());
        row.put("fulfilled", order.isFulfilled());
        return row;
    }

    private Map<String, Object> orderToValueEvidenceMap(Order order) {
        Map<String, Object> row = new HashMap<>();
        Map<String, Object> fulfillment = orderService.getCustomerValueFulfillmentEvidence(order);
        String payType = order.getPayType() == null ? "" : order.getPayType().trim().toLowerCase();
        String provider = payType.contains("wechat") ? "wechat" :
                (payType.contains("alipay") || "page".equals(payType) ? "alipay" : "");
        boolean refunded = order.getRefundedAmount() == null || order.getRefundedAmount().signum() != 0
                || !("none".equalsIgnoreCase(order.getRefundStatus()) || "rejected".equalsIgnoreCase(order.getRefundStatus()));
        row.put("out_trade_no", order.getOutTradeNo());
        addSettlementEvidence(order, row);
        row.put(
                "enterprise_subject_id",
                order.getEnterpriseSubjectId() == null ? "" : order.getEnterpriseSubjectId()
        );
        row.put("status", order.getStatus());
        row.put("subject", order.getSubject());
        row.put("order_kind", order.getOrderKind() == null ? "" : order.getOrderKind());
        row.put("plan_id", order.getPlanId() == null ? "" : order.getPlanId());
        row.put("item_id", order.getItemId() == null ? 0 : order.getItemId());
        row.put(
                "total_amount",
                order.getTotalAmount() == null ? "0.00" : order.getTotalAmount().toPlainString()
        );
        row.put("paid_at", toUtcTimestamp(order.getPaidAt()));
        row.put("payment_provider", provider);
        row.put("provider_trade_no", order.getTradeNo() == null ? "" : order.getTradeNo());
        row.put("provider_verification", "java_gateway_verified");
        row.put("provider_test_mode", alipayDebug);
        row.put("payment_environment", normalizedDeployTier());
        row.put("refunded", refunded);
        row.put("fulfilled", order.isFulfilled());
        row.put("fulfillment_verified", Boolean.TRUE.equals(fulfillment.get("verified")));
        row.put("fulfillment_reason", String.valueOf(fulfillment.getOrDefault("reason", "")));
        row.put("fulfillment_artifact_id", String.valueOf(fulfillment.getOrDefault("artifact_id", "")));
        row.put(
                "fulfillment_artifact_sha256",
                String.valueOf(fulfillment.getOrDefault("artifact_sha256", ""))
        );
        row.put(
                "fulfillment_artifact_kind",
                String.valueOf(fulfillment.getOrDefault("artifact_kind", ""))
        );
        Object fulfilledAt = fulfillment.get("fulfilled_at");
        row.put(
                "fulfilled_at",
                fulfilledAt instanceof LocalDateTime ? toUtcTimestamp((LocalDateTime) fulfilledAt) : ""
        );
        row.put("acceptance_verified", Boolean.TRUE.equals(fulfillment.get("acceptance_verified")));
        row.put(
                "acceptance_reason",
                String.valueOf(fulfillment.getOrDefault("acceptance_reason", ""))
        );
        Object acceptedAt = fulfillment.get("accepted_at");
        row.put(
                "accepted_at",
                acceptedAt instanceof LocalDateTime ? toUtcTimestamp((LocalDateTime) acceptedAt) : ""
        );
        return row;
    }

    private String normalizedDeployTier() {
        return deployTier == null ? "local" : deployTier.trim().toLowerCase();
    }

    private static String toUtcTimestamp(LocalDateTime value) {
        if (value == null) {
            return "";
        }
        return value.atZone(BUSINESS_ZONE).withZoneSameInstant(ZoneOffset.UTC).toInstant().toString();
    }
}
