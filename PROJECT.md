# VieNeu-TTS: patches riêng của fork

Fork `mrss2707/VieNeu-TTS`, dùng làm submodule SDK cho SaiTTS (`../SaiTTS/VieNeu-TTS`).
Nhánh `develop` = upstream (`pnnbao97/VieNeu-TTS`) + các patch dưới đây.
**Mỗi lần merge `main`/upstream vào `develop`, phải kiểm từng patch ở đây còn đủ logic và test còn xanh.**
Mã nguồn upstream bị xung đột thì giữ hành vi upstream, rồi gắn lại patch theo đúng các bất biến ghi dưới.

## Mục lục patch

| # | Patch | Commit | File | Người dùng | Trạng thái |
|---|---|---|---|---|---|
| F1 | `V3TurboVieNeuTTS.infer_batch_items`: chạy một lô với mỗi item một giọng | `677c5d8` (2026-12-02) | `src/vieneu/v3turbo.py`, `tests/test_v3turbo_batch_items.py` | SaiTTS worker `adapters/vieneu.py` (plan 005 A) | Chỉ có ở fork, chưa gửi upstream |

## F1: gom lô nhiều giọng (`infer_batch_items`)

**Mục đích.** `infer_batch` của upstream resolve **một** giọng cho cả lô. SaiTTS cần ghép job của nhiều user, mỗi user một giọng, vào cùng một lô GPU. Cùng 16 câu, thông lượng tăng từ 2,48 lên 12,04 job/s trên RTX 3060 (báo cáo SaiTTS `eval/reports/mixed-batch-2026-12-02.md`). Engine batch (`v3_turbo_serve/engine.py`, `generate_batch` và `_prompt_embeds`) đã nhận `speaker_emb`/`ref_codes` **theo từng request**. Vì vậy patch chỉ thêm API ở lớp `V3TurboVieNeuTTS` và **không sửa engine**.

**Thêm 3 method, không sửa method nào có sẵn:**
- `_ref_frames(ref_codes) -> int`: số frame của `ref_codes`, trả 0 nếu không có.
- `_infer_chunks_multi(chunks, refs, use_ref_codes, batch_size, sampling)`: giống `_infer_chunks`, nhưng `refs[i]` là `(speaker_emb, ref_codes)` riêng của chunk i.
- `infer_batch_items(items, *, temperature, top_k, top_p, max_new_frames, repetition_penalty, repetition_window, max_chars, batch_size, denoise, use_ref_codes)`.
  - Mỗi item có dạng `{"text", "voice", "ref_audio", "apply_watermark"}`.
  - Hàm trả về một waveform cho mỗi item, theo đúng thứ tự đầu vào.

**Bất biến. Sau khi merge phải còn đủ, nếu không SaiTTS ra sai giọng hoặc sai watermark:**
1. **Mỗi request của engine mang giọng của chính item sở hữu chunk đó.** `reqs[j]` lấy `speaker_emb`/`ref_codes` từ `refs[j]`, không bao giờ từ item đầu lô.
2. **Thứ tự đầu ra luôn bằng thứ tự đầu vào.** Chunk được sắp lại theo độ dài prompt rồi trả về đúng chỉ số (`wavs[j]`). Chunk ghép về item theo `owner`.
3. **Watermark theo từng item** (`apply_watermark` của item, mặc định `True`), áp sau khi ghép chunk. Không dùng cờ của item đầu cho cả lô. Đây là yêu cầu pháp lý với giọng clone (SaiTTS H20).
4. **Sắp chunk theo độ dài prompt thực** = `_ref_frames(ref_codes)` (khi `use_ref_codes`) + độ dài phoneme, để giảm left-padding giữa giọng tham chiếu dài và ngắn.
5. **Sampling là vô hướng cho cả lô** (temperature/top_k/top_p là khoá CUDA graph `engine._get_graph`). Giọng không được thành khoá graph.
6. **Khi không có batch engine (CPU/ONNX) hoặc `batch_size == 1`:** chạy tuần tự từng item qua `_infer_chunks`, cho kết quả như `infer`.
7. **Giọng lỗi thì raise `ValueError` trước khi sinh audio.** SaiTTS resolve giọng từng job trước, để job lỗi chỉ fail riêng nó.
8. `infer`, `infer_batch` và engine giữ nguyên hành vi upstream.

**F1 dựa vào các hàm nội bộ sau của upstream.** Upstream đổi tên hoặc chữ ký hàm nào thì phải sửa F1 theo:
- `_resolve_ref(voice, ref_audio, denoise, use_ref_codes) -> (speaker_emb, ref_codes)`
- `_get_batch_engine()`
- `_fused_available()`
- `_infer_chunks(...)`
- `self.engine.infer(phonemes=, speaker_emb=, ref_codes=, use_ref_codes=, ...)`
- `engine.generate_batch(reqs, **sampling)` với `reqs[i] = {"phonemes", "speaker_emb", "ref_codes", "use_ref_codes"}`
- `_apply_watermark`
- `max_expected_frames`
- `_cap_frames`
- `phonemize_text_with_emotions`
- `normalize_to_chunks_v3_with_gaps`
- `join_audio_chunks`
- `gaps_to_silence`

**Kiểm sau khi merge:**
```bash
# CPU, không cần CUDA: engine được mock
pytest tests/test_v3turbo_batch_items.py -q
# Phía SaiTTS, chạy trong repo SaiTTS
cd ../worker && uv run pytest -q tests/test_mixed_voice_batch.py
```
Kiểm thật trên GPU: SaiTTS `worker/scripts/mixed_batch_check.py` (bench/gen/wm/score/gate), chạy từ bản copy riêng trên máy GPU.
Chỉ ghim phiên bản SDK mới cho SaiTTS khi thông lượng và cổng chất lượng không tệ hơn báo cáo 2026-12-02.

**Ghim phía SaiTTS.** `worker/runtimes/vieneu/pyproject.toml` cài `vieneu` từ commit fork có F1, vì bản PyPI không có F1. Nếu SaiTTS quay về bản PyPI, adapter tự lùi về đường một giọng mỗi lô: chạy đúng nhưng chậm hơn.

## Ghi chú merge
- 2026-12-02: `origin/main` đã có 3.8.5, gồm thay đổi trong `v3turbo.py` (`f01ac57`: tmpdir fallback). `develop` chưa merge 3.8.5. Khi merge, kiểm lại F1 theo các mục trên.
