# F9 — Gợi ý nhà hàng thông minh có giải thích & fallback (`UC-AI01`)

Tài liệu mô tả kiến trúc, hợp đồng API, luật xếp hạng xác định, cơ chế fallback và cách kiểm thử nhóm chức năng **F9** (Issue `#108`, Spec `src/specs/011-f9-intelligent-assistance/`, [ADR 0004](adr/0004-f9-deterministic-recommender-with-llm-fallback.md)).

## 1. Phạm vi & Nguyên tắc thiết kế

- **Core PA5 (`UC-AI01`):** Gợi ý nhà hàng theo nhu cầu (có cấu trúc hoặc một câu mô tả tự nhiên), giải thích `1–2` câu bám sát dữ liệu đã duyệt, hỗ trợ fallback về rule-based / tìm kiếm F3 và chuyển tiếp sang đặt bàn F5.
- **Ngoài phạm vi bắt buộc:** RAG Q&A (`FR-9.4` / `UC-AI02`) và OCR thực đơn (`FR-9.5` / `UC-AI03`) giữ ở trạng thái candidate riêng.
- **Không lưu hồ sơ định danh (`PRIV-01`):** Yêu cầu checkbox đồng ý xử lý nhu cầu trong phiên (`consent_granted = true`); từ chối sẽ trả `422 CONSENT_REQUIRED` và vẫn dùng được F3 bình thường.

## 2. Ràng buộc cứng & Luật xếp hạng (`100` điểm)

### Ràng buộc cứng (không bao giờ tự ý nới)
1. `VenueModel.status == "approved"` (chưa duyệt/tạm ngưng không bao giờ xuất hiện).
2. `VenueModel.max_capacity >= party_size` và nhà hàng mở cửa + còn slot `"available"` (không bị F7 block, `remaining_capacity >= party_size`) qua `calculate_public_availability()`.
3. Toàn bộ `mandatory_amenities` (nếu người dùng đánh dấu bắt buộc) phải khớp tiện ích của quán.

### Trọng số chấm điểm xác định
- **Khu vực (`25` điểm):** khớp chuẩn hóa VN/EN (`Quận 1` / `District 1`, ...).
- **Ẩm thực (`25` điểm):** khớp chuẩn hóa VN/EN (`Ẩm thực Việt`, `Nhật Bản`, `Lẩu & Nướng`, `Hải sản`, `Ẩm thực Chay`, ...).
- **Ngân sách (`20` điểm):** giao thoa khoảng `[min_budget_vnd, max_budget_vnd]` của quán (`20` điểm nếu khớp, `10` điểm nếu tiệm cận).
- **Dịp, tiện ích & món ăn F4 (`20` điểm):** khớp dịp (`Gia đình`, `Sinh nhật`, `Hẹn hò`, `Tiếp khách`, `Đặt tiệc`), tiện ích (`Phòng riêng`, `Chỗ đậu ô tô`, ...) và món ăn khả dụng (`DishModel.deleted_at IS NULL AND is_available = true`).
- **Chất lượng & ưu đãi khung giờ (`10` điểm):** `rating` đã duyệt (`<= 8` điểm) + `discount_percent > 0` (`+2` điểm).
- **Tie-breaker ổn định:** `(-total_score, -len(matched_attributes), -rating, -review_count, venue_id)`.

## 3. Cơ chế Fallback & LLM tùy chọn

1. **Nới lỏng tiêu chí mềm (`AF-1`):** Nếu `0` quán khớp đồng thời mọi tiêu chí mềm, hệ thống nới dần theo thứ tự (`từ khóa món/mô tả` → `dịp & tiện ích` → `ngân sách` → `ẩm thực` → `khu vực`) trong khi giữ nguyên ràng buộc cứng và liệt kê rõ trong `relaxed_constraints[]`.
2. **Không có kết quả (`AF-2`):** Trả `items = []`, `fallback_used = true`, `fallback_reason = "no_eligible_venues"`, gợi ý khung giờ lân cận (`suggested_times`) và `f3_fallback_filters` để chuyển sang F3 (`UC-C04`).
3. **LLM tùy chọn & Rule-based Fallback (`AF-3`):**
   - Cấu hình qua `.env`: `F9_LLM_ENABLED`, `F9_LLM_PROVIDER` (`gemini` hoặc `openai`), `F9_LLM_MODEL`, `F9_LLM_API_KEY`, `F9_LLM_TIMEOUT_SECONDS` (mặc định `2.0s`, gửi Gemini key qua header `x-goog-api-key`, biến rỗng `""` tự fallback về giá trị mặc định). Không commit key thật.
   - Kết quả từ LLM bắt buộc qua kiểm tra grounding số liệu (`_is_grounded_explanation`); nếu thiếu key, lỗi mạng, timeout hoặc LLM bịa số liệu, backend tự động fallback `< 500 ms` sang template xác định (`explanation_mode = "rule_based_fallback"`).

## 4. API Endpoints & Giao diện (`apps/web`)

- `GET /api/recommendations/options` — Trả danh sách khu vực, ẩm thực, tiện ích, dịp và biên ngân sách/sức chứa từ các quán đã duyệt.
- `POST /api/recommendations` — Nhận `RecommendationRequestIn`, trả `RecommendationResponseOut` kèm `items[]` (thứ hạng, điểm, `score_breakdown`, `explanation`, `factual_badges`, `availability_snapshot`, `recommended_slot`) và `f3_fallback_filters`.
- Frontend `apps/web/src/RecommenderModal.tsx` & `RecommenderResults.tsx` mở từ nút `✦ Trợ lý AI` / `.ai-fab` / thẻ CTA, cho phép nhập form + 1 câu mô tả, bấm **Đặt bàn (`recommended_slot`)** để mở `BookingFlow` F5 đã điền sẵn ngày/giờ/số khách.

## 5. Bộ dữ liệu đánh giá & Lệnh kiểm tra

- Bộ dữ liệu đánh giá offline 30 kịch bản: `backend/app/fixtures/f9_eval_dataset.json` (kiểm chứng `0` quán chưa duyệt, `100%` factual grounding, `Precision@3 >= 0.85`, `p95 < 2.5s`, fallback `< 500ms`).
- Test cases PA5: [docs/test-cases/f9-recommendations.md](test-cases/f9-recommendations.md).

```bash
PYTHONPATH=backend .venv/bin/ruff check backend/app backend/tests
PYTHONPATH=backend .venv/bin/pytest backend/tests/test_f9_recommendations.py -v
./scripts/frontend.sh check:files
./scripts/frontend.sh typecheck
./scripts/frontend.sh build
./scripts/frontend.sh test:e2e
```
