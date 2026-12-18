/*
Helper to extract values from the CAMOU_CONFIG environment variable(s).
Written by daijro.
*/

#pragma once
#include "json.hpp"
#include <memory>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>
#include <cstdint>
#include <optional>
#include <codecvt>
#include "mozilla/glue/Debug.h"
#include <cstdlib>
#include <cstdio>
#include <mutex>
#include <variant>
#include <cstddef>
#include <vector>
#include <unordered_map>
#include <cstring>
#include <algorithm>
#include <chrono>
#include <cmath>
#include "mozilla/TimeStamp.h"

#ifdef _WIN32
#  include <windows.h>
#endif

namespace MaskConfig {

// Function to get the value of an environment variable as a UTF-8 string.
inline std::optional<std::string> get_env_utf8(const std::string& name) {
#ifdef _WIN32
  std::wstring wName(name.begin(), name.end());
  DWORD size = GetEnvironmentVariableW(wName.c_str(), nullptr, 0);
  if (size == 0) return std::nullopt;  // Environment variable not found

  std::vector<wchar_t> buffer(size);
  GetEnvironmentVariableW(wName.c_str(), buffer.data(), size);
  std::wstring wValue(buffer.data());

  // Convert UTF-16 to UTF-8
  std::wstring_convert<std::codecvt_utf8_utf16<wchar_t>> converter;
  return converter.to_bytes(wValue);
#else
  const char* value = std::getenv(name.c_str());
  if (!value) return std::nullopt;
  return std::string(value);
#endif
}

inline nlohmann::json LoadJson() {
  nlohmann::json jsonConfig;
  {
    std::string jsonString;
    int index = 1;

    while (true) {
      std::string envName = "CAMOU_CONFIG_" + std::to_string(index);
      auto partialConfig = get_env_utf8(envName);
      if (!partialConfig) break;

      jsonString += *partialConfig;
      index++;
    }

    if (jsonString.empty()) {
      // Check for the original CAMOU_CONFIG as fallback
      auto originalConfig = get_env_utf8("CAMOU_CONFIG");
      if (originalConfig) jsonString = *originalConfig;
    }

    if (jsonString.empty()) {
      return nlohmann::json{};
    }

    // Validate
    if (!nlohmann::json::accept(jsonString)) {
      printf_stderr("ERROR: Invalid JSON passed to CAMOU_CONFIG!\n");
      return nlohmann::json{};
    }

    jsonConfig = nlohmann::json::parse(jsonString);
  }
  return jsonConfig;
}

// The config is parsed once and never changes. Spoofed getters read it on
// every call (screen.width, devicePixelRatio, WebGL getParameter...), so a
// lookup has to cost about what the stock getter does: a function-local
// static instead of std::call_once, and one search per key through a
// string_view, where each getter used to build a std::string (a heap
// allocation) and search two or three times. Measured in the browser against
// stock Firefox 152.0.4 before this: screen.availWidth 1211 ns vs 239 ns,
// devicePixelRatio 134 ns vs 40 ns, from script, which a page can time.
inline const nlohmann::json& GetJson() {
  static const nlohmann::json jsonConfig = LoadJson();
  return jsonConfig;
}

// Hash indexes over the config's keys, built once. json objects are ordered
// maps, and walking one per lookup cost ~40 ns against a 52-key launch config
// (std::unordered_map still ~24 ns) -- as much as a whole stock getter like
// devicePixelRatio. This table is open-addressed at under half load, hashes
// the length and the first and last 8 bytes, and confirms with one compare:
// ~5 ns. The string_views point at the parsed config's own keys, which live
// as long as it does. Indexed: the top level, and every object directly under
// it (the WebGL parameter tables and the like).
template <typename V>
class FlatIndex {
 public:
  FlatIndex() = default;

  explicit FlatIndex(size_t aCount) {
    size_t capacity = 16;
    while (capacity < aCount * 2 + 1) capacity *= 2;
    mSlots.assign(capacity, Slot{});
    mMask = capacity - 1;
  }

  // `value` must be non-null; keys must be unique and outlive the index.
  void Insert(std::string_view key, V value) {
    size_t i = Hash(key) & mMask;
    while (mSlots[i].value) i = (i + 1) & mMask;
    mSlots[i] = Slot{key, value};
  }

  V Find(std::string_view key) const {
    if (mSlots.empty()) return nullptr;
    for (size_t i = Hash(key) & mMask; mSlots[i].value; i = (i + 1) & mMask) {
      if (mSlots[i].key == key) return mSlots[i].value;
    }
    return nullptr;
  }

 private:
  struct Slot {
    std::string_view key;
    V value = nullptr;
  };

  static size_t Hash(std::string_view key) {
    uint64_t head = 0;
    uint64_t tail = 0;
    size_t n = key.size();
    if (n >= 8) {
      std::memcpy(&head, key.data(), 8);
      std::memcpy(&tail, key.data() + n - 8, 8);
    } else {
      std::memcpy(&head, key.data(), n);
    }
    uint64_t h = (head * 0x9E3779B97F4A7C15ULL) ^ ((tail + n) * 0xC2B2AE3D27D4EB4FULL);
    return static_cast<size_t>(h ^ (h >> 31));
  }

  std::vector<Slot> mSlots;
  size_t mMask = 0;
};

using KeyIndex = FlatIndex<const nlohmann::json*>;

inline KeyIndex IndexObject(const nlohmann::json& obj) {
  KeyIndex index(obj.size());
  for (auto it = obj.begin(); it != obj.end(); ++it) {
    index.Insert(std::string_view(it.key()), &*it);
  }
  return index;
}

// WebGL parameter tables keyed by the enum itself. getParameter is answered
// from them on every call, and formatting the enum into a decimal key and
// hashing two strings per call still left MAX_TEXTURE_SIZE at 49 ns against
// stock's 13 ns. An integer probe does not format or hash a string.
class EnumIndex {
 public:
  EnumIndex() = default;

  explicit EnumIndex(const nlohmann::json& table) {
    size_t capacity = 16;
    while (capacity < table.size() * 2 + 1) capacity *= 2;
    mSlots.assign(capacity, Slot{});
    mMask = capacity - 1;
    for (auto it = table.begin(); it != table.end(); ++it) {
      uint32_t pname = 0;
      if (!ParseEnum(it.key(), pname)) continue;
      size_t i = Hash(pname) & mMask;
      while (mSlots[i].value) i = (i + 1) & mMask;
      mSlots[i] = Slot{pname, &*it};
    }
  }

  const nlohmann::json* Find(uint32_t pname) const {
    if (mSlots.empty()) return nullptr;
    for (size_t i = Hash(pname) & mMask; mSlots[i].value; i = (i + 1) & mMask) {
      if (mSlots[i].pname == pname) return mSlots[i].value;
    }
    return nullptr;
  }

 private:
  struct Slot {
    uint32_t pname = 0;
    const nlohmann::json* value = nullptr;
  };

  // Only canonical decimal keys ("3379"): the string lookup they replace
  // matched exactly that spelling.
  static bool ParseEnum(const std::string& key, uint32_t& out) {
    if (key.empty() || key.size() > 10 || (key.size() > 1 && key[0] == '0')) {
      return false;
    }
    uint64_t value = 0;
    for (char c : key) {
      if (c < '0' || c > '9') return false;
      value = value * 10 + static_cast<uint64_t>(c - '0');
    }
    if (value > UINT32_MAX) return false;
    out = static_cast<uint32_t>(value);
    return true;
  }

  static size_t Hash(uint32_t pname) {
    return static_cast<size_t>((static_cast<uint64_t>(pname) * 0x9E3779B97F4A7C15ULL) >> 32);
  }

  std::vector<Slot> mSlots;
  size_t mMask = 0;
};

struct ConfigIndex {
  EnumIndex glParams;
  EnumIndex gl2Params;
  KeyIndex top;
  // Every object directly under the top level, by address (Find(obj, key))
  // and by name (FindNested, the WebGL getParameter path).
  std::unordered_map<const nlohmann::json*, KeyIndex> tables;
  FlatIndex<const KeyIndex*> tablesByName;
};

inline const ConfigIndex& GetIndex() {
  static const ConfigIndex index = [] {
    ConfigIndex built;
    const auto& data = GetJson();
    if (!data.is_object()) return built;
    built.top = IndexObject(data);
    for (const auto& value : data) {
      if (value.is_object()) built.tables.emplace(&value, IndexObject(value));
    }
    for (auto [name, target] : {std::pair{"webGl:parameters", &built.glParams},
                                std::pair{"webGl2:parameters", &built.gl2Params}}) {
      const auto* table = built.top.Find(name);
      if (table && table->is_object()) *target = EnumIndex(*table);
    }
    // unordered_map nodes do not move, so these pointers stay valid.
    built.tablesByName = FlatIndex<const KeyIndex*>(built.tables.size());
    for (auto it = data.begin(); it != data.end(); ++it) {
      auto table = built.tables.find(&*it);
      if (table != built.tables.end()) {
        built.tablesByName.Insert(std::string_view(it.key()), &table->second);
      }
    }
    return built;
  }();
  return index;
}

// The value stored under `key` in `obj`, or null when `obj` is not an object
// or has no such key. Never allocates.
inline const nlohmann::json* Find(const nlohmann::json& obj,
                                  std::string_view key) {
  if (!obj.is_object()) return nullptr;
  const auto& index = GetIndex();
  if (&obj == &GetJson()) return index.top.Find(key);
  auto table = index.tables.find(&obj);
  if (table != index.tables.end()) return table->second.Find(key);
  auto it = obj.find(key);
  return it == obj.end() ? nullptr : &*it;
}

inline const nlohmann::json* Find(std::string_view key) {
  return GetIndex().top.Find(key);
}

inline bool HasKey(std::string_view key, const nlohmann::json& data) {
  return Find(data, key) != nullptr;
}

inline std::optional<std::string> GetString(std::string_view key) {
  const auto* value = Find(key);
  if (!value) return std::nullopt;
  return value->get<std::string>();
}

inline std::vector<std::string> GetStringList(std::string_view key) {
  std::vector<std::string> result;
  const auto* value = Find(key);
  if (!value) return {};
  for (const auto& item : *value) {
    result.push_back(item.get<std::string>());
  }
  return result;
}

inline std::vector<std::string> GetStringListLower(std::string_view key) {
  std::vector<std::string> result = GetStringList(key);
  for (auto& str : result) {
    std::transform(str.begin(), str.end(), str.begin(),
                   [](unsigned char c) { return std::tolower(c); });
  }
  return result;
}

/**
 * The spoofed font family allowlist ("fonts"), lowercased and cached for the
 * lifetime of the process. CAMOU_CONFIG is read once at startup and never
 * changes, and the gfx font lookup paths consult this on every family
 * resolution, so re-parsing the JSON per call is not an option.
 * An empty list means no font spoofing is configured.
 */
inline const std::vector<std::string>& FontAllowlist() {
  static const std::vector<std::string> fonts = GetStringListLower("fonts");
  return fonts;
}

inline bool HasFontAllowlist() { return !FontAllowlist().empty(); }

/**
 * Whether a font family may be used. `family` must already be lowercased
 * (gfxPlatformFontList::GenerateFontListKey output is). Always true when no
 * allowlist is configured.
 */
inline bool IsFontAllowed(std::string_view family) {
  const auto& fonts = FontAllowlist();
  if (fonts.empty()) return true;
  return std::find(fonts.begin(), fonts.end(), family) != fonts.end();
}

template <typename T>
inline std::optional<T> GetUintImpl(std::string_view key) {
  const auto* value = Find(key);
  if (!value) return std::nullopt;
  if (value->is_number_unsigned()) return value->get<T>();
  printf_stderr("ERROR: Value for key '%.*s' is not an unsigned integer\n",
                static_cast<int>(key.size()), key.data());
  return std::nullopt;
}

inline std::optional<uint64_t> GetUint64(std::string_view key) {
  return GetUintImpl<uint64_t>(key);
}

inline std::optional<uint32_t> GetUint32(std::string_view key) {
  return GetUintImpl<uint32_t>(key);
}

inline std::optional<int32_t> GetInt32(std::string_view key) {
  const auto* value = Find(key);
  if (!value) return std::nullopt;
  if (value->is_number_integer()) return value->get<int32_t>();
  printf_stderr("ERROR: Value for key '%.*s' is not an integer\n",
                static_cast<int>(key.size()), key.data());
  return std::nullopt;
}

inline std::optional<double> GetDouble(std::string_view key) {
  const auto* value = Find(key);
  if (!value) return std::nullopt;
  if (value->is_number_float()) return value->get<double>();
  if (value->is_number_unsigned() || value->is_number_integer())
    return static_cast<double>(value->get<int64_t>());
  printf_stderr("ERROR: Value for key '%.*s' is not a double\n",
                static_cast<int>(key.size()), key.data());
  return std::nullopt;
}

// For the rare caller that must tell an unset key from false. A plain
// std::optional<bool> in a condition tests presence, not the value, so the
// common case is GetBool below.
inline std::optional<bool> GetOptionalBool(std::string_view key) {
  const auto* value = Find(key);
  if (!value) return std::nullopt;
  if (value->is_boolean()) return value->get<bool>();
  printf_stderr("ERROR: Value for key '%.*s' is not a boolean\n",
                static_cast<int>(key.size()), key.data());
  return std::nullopt;
}

inline bool GetBool(std::string_view key) {
  return GetOptionalBool(key).value_or(false);
}

// The OS an identity presents, from its navigator.platform. None means no
// platform is configured; Other, one no identity uses.
enum class SpoofedOS { None, Windows, MacOS, Linux, Other };

// The OS this build runs on. An identity presenting it needs no OS spoof: the
// host's own answer is the one stock gives on this machine.
constexpr SpoofedOS HostOS() {
#if defined(XP_WIN)
  return SpoofedOS::Windows;
#elif defined(XP_MACOSX)
  return SpoofedOS::MacOS;
#elif defined(MOZ_WIDGET_GTK)
  return SpoofedOS::Linux;
#else
  return SpoofedOS::Other;
#endif
}

// Narrow or UTF-16: a context's navigator.platform is stored as UTF-16, and
// the getters that ask for its OS are page-callable, so it is matched without
// a conversion.
template <typename CharT>
inline SpoofedOS SpoofedOSForImpl(std::basic_string_view<CharT> platform) {
  const auto startsWith = [&](std::string_view prefix) {
    if (platform.size() < prefix.size()) return false;
    for (size_t i = 0; i < prefix.size(); i++) {
      if (platform[i] != static_cast<CharT>(prefix[i])) return false;
    }
    return true;
  };
  const auto equals = [&](std::string_view literal) {
    return platform.size() == literal.size() && startsWith(literal);
  };
  if (equals("Win32")) return SpoofedOS::Windows;
  if (equals("MacIntel")) return SpoofedOS::MacOS;
  if (startsWith("Linux")) return SpoofedOS::Linux;
  return SpoofedOS::Other;
}

inline SpoofedOS SpoofedOSFor(std::string_view platform) {
  return SpoofedOSForImpl(platform);
}

inline SpoofedOS SpoofedOSFor(std::u16string_view platform) {
  return SpoofedOSForImpl(platform);
}

// The launch's OS. Only process-wide decisions use it; anything a page of one
// context can observe asks NavigatorManager::GetSpoofedOS for that context's.
inline SpoofedOS GetSpoofedOS() {
  static const SpoofedOS os = [] {
    auto platform = GetString("navigator.platform");
    return platform ? SpoofedOSFor(*platform) : SpoofedOS::None;
  }();
  return os;
}

// The time a driven input event carries. Windows stamps input with its tick
// count (GetMessageTime): whole milliseconds that advance 15.625 ms at a time.
// The tick is read off steady_clock, which every process shares, through an
// anchor taken once, so gaps between one process's events are exact.
inline mozilla::TimeStamp InputTimeStamp() {
  const auto now = mozilla::TimeStamp::Now();
  if (GetSpoofedOS() != SpoofedOS::Windows) return now;
  static const auto anchor = std::pair{
      now, std::chrono::duration<double, std::milli>(
               std::chrono::steady_clock::now().time_since_epoch())
               .count()};
  const double ms = anchor.second + (now - anchor.first).ToMilliseconds();
  const double tick = std::floor(std::floor(ms / 15.625) * 15.625);
  return now - mozilla::TimeDuration::FromMilliseconds(ms - tick);
}

// The ephemeral port range of an OS, which is where its kernel puts a socket
// bound to port 0. A page sees these ports in WebRTC candidates.
inline std::optional<std::pair<uint16_t, uint16_t>> SpoofedEphemeralPorts(
    SpoofedOS aOS = GetSpoofedOS()) {
  switch (aOS) {
    case SpoofedOS::Windows:
    case SpoofedOS::MacOS:
      return std::pair<uint16_t, uint16_t>{49152, 65535};
    case SpoofedOS::Linux:
      // The kernel's default net.ipv4.ip_local_port_range.
      return std::pair<uint16_t, uint16_t>{32768, 60999};
    default:
      return std::nullopt;
  }
}

// The native line break of the OS an identity presents: "\r\n" on Windows,
// "\n" on macOS and Linux, and, without an identity, the build's own. A page
// observes it in a Blob's {endings: "native"} size and in the plain-text
// serializer's line separators, so it is answered from the presented OS, never
// the build's -- a Windows identity on a Linux host must report CRLF, as a real
// Windows Firefox would.
inline bool NativeLineBreakIsCRLF(SpoofedOS aOS = GetSpoofedOS()) {
  switch (aOS) {
    case SpoofedOS::Windows:
      return true;
    case SpoofedOS::MacOS:
    case SpoofedOS::Linux:
      return false;
    default:
#ifdef XP_WIN
      return true;
#else
      return false;
#endif
  }
}

inline std::optional<std::array<uint32_t, 4>> GetRect(std::string_view left,
                                                     std::string_view top,
                                                     std::string_view width,
                                                     std::string_view height) {
  std::array<std::optional<uint32_t>, 4> values = {
      GetUint32(left).value_or(0), GetUint32(top).value_or(0), GetUint32(width),
      GetUint32(height)};

  if (!values[2].has_value() || !values[3].has_value()) {
    if (values[2].has_value() ^ values[3].has_value())
      printf_stderr(
          "Both %.*s and %.*s must be provided. Using default behavior.\n",
          static_cast<int>(height.size()), height.data(),
          static_cast<int>(width.size()), width.data());
    return std::nullopt;
  }

  std::array<uint32_t, 4> result;
  std::transform(values.begin(), values.end(), result.begin(),
                 [](const auto& value) { return value.value(); });

  return result;
}

// The screen the identity claims, for a widget layer that has only that one
// screen (headless, the launcher's virtual display): its rect at the origin
// and its available rect inside it, in device pixels at aScale.
// screen.availLeft/availTop are desktop coordinates, so on a second monitor
// the available rect starts at x 1920. Moving it by the screen's own offset
// (whatever of it runs past the screen) keeps it inside the screen: otherwise
// Firefox keeps popups in the 640 px left of a 2560 px screen at x 1920, and
// a date picker opens far from its input.
struct ClaimedScreen {
  std::array<int32_t, 4> rect;
  std::array<int32_t, 4> avail;
};

// A panel's length in device pixels from its rounded CSS length: panels come in
// multiples of 8, so 1382 at 2.5 is 3456 px (1382.4 CSS px, which stock keeps
// for device-width), not 3455.
inline int32_t PanelPixels(int64_t aCss, double aScale) {
  const auto nearest = static_cast<int32_t>(std::lround(aCss * aScale));
  for (int32_t px = nearest - 8; px <= nearest + 8; ++px) {
    if (px > 0 && px % 8 == 0 && std::lround(px / aScale) == aCss) return px;
  }
  return nearest;
}

inline std::optional<ClaimedScreen> GetClaimedScreen(double aScale) {
  auto width = GetUint32("screen.width");
  auto height = GetUint32("screen.height");
  if (!width || !*width || !height || !*height) return std::nullopt;
  std::array<int64_t, 4> avail = {0, 0, *width, *height};
  if (auto rect = GetRect("screen.availLeft", "screen.availTop",
                          "screen.availWidth", "screen.availHeight")) {
    avail = {(*rect)[0], (*rect)[1], (*rect)[2], (*rect)[3]};
    avail[0] -= std::max<int64_t>(0, avail[0] + avail[2] - *width);
    avail[1] -= std::max<int64_t>(0, avail[1] + avail[3] - *height);
  }
  auto px = [aScale](int64_t v) {
    return static_cast<int32_t>(std::lround(v * aScale));
  };
  const int32_t panelWidth = PanelPixels(*width, aScale);
  const int32_t panelHeight = PanelPixels(*height, aScale);
  // An available rect as wide or tall as the screen is so in device pixels too.
  return ClaimedScreen{
      {0, 0, panelWidth, panelHeight},
      {px(avail[0]), px(avail[1]),
       avail[2] == *width ? panelWidth : px(avail[2]),
       avail[3] == *height ? panelHeight : px(avail[3])}};
}

// Helpers for WebGL

// The node at config[domain][key], or null. WebGL answers getParameter from
// these tables on every call, so this returns a pointer into the parsed
// config rather than a copy.
inline const nlohmann::json* FindNested(std::string_view domain,
                                        std::string_view key) {
  const KeyIndex* table = GetIndex().tablesByName.Find(domain);
  return table ? table->Find(key) : nullptr;
}

// The webGl[2]:parameters entry for a WebGL enum, or null.
inline const nlohmann::json* FindGLParam(uint32_t pname, bool isWebGL2) {
  const auto& index = GetIndex();
  return (isWebGL2 ? index.gl2Params : index.glParams).Find(pname);
}

inline std::optional<nlohmann::json> GetNested(std::string_view domain,
                                               std::string_view keyStr) {
  if (const auto* value = FindNested(domain, keyStr)) return *value;
  return std::nullopt;
}

inline std::optional<
    std::variant<int64_t, bool, double, std::string, std::nullptr_t>>
GLParam(uint32_t pname, bool isWebGL2) {
  const auto* value = FindGLParam(pname, isWebGL2);
  if (!value) return std::nullopt;
  const auto& data = *value;
  if (data.is_null()) return std::nullptr_t();
  if (data.is_number_integer()) return data.get<int64_t>();
  if (data.is_boolean()) return data.get<bool>();
  if (data.is_number_float()) return data.get<double>();
  if (data.is_string()) return data.get<std::string>();
  return std::nullopt;
}

template <typename T>
inline T MParamGL(uint32_t pname, T defaultValue, bool isWebGL2) {
  if (const auto* value = FindGLParam(pname, isWebGL2)) {
    return value->get<T>();
  }
  return defaultValue;
}

inline std::optional<std::array<int32_t, 3UL>> MShaderData(
    uint32_t shaderType, uint32_t precisionType, bool isWebGL2) {
  std::string valueName =
      std::to_string(shaderType) + "," + std::to_string(precisionType);
  if (const auto* value =
          FindNested(isWebGL2 ? "webGl2:shaderPrecisionFormats"
                              : "webGl:shaderPrecisionFormats",
                     valueName)) {
    // Convert {rangeMin: int, rangeMax: int, precision: int} to array
    const auto& data = *value;
    // Assert rangeMin, rangeMax, and precision are present
    if (!data.contains("rangeMin") || !data.contains("rangeMax") ||
        !data.contains("precision")) {
      return std::nullopt;
    }
    return std::array<int32_t, 3U>{data["rangeMin"].get<int32_t>(),
                                   data["rangeMax"].get<int32_t>(),
                                   data["precision"].get<int32_t>()};
  }
  return std::nullopt;
}

// A Linux voice list is speech-dispatcher's: every espeak-ng language, alone
// and then with each variant ("Afrikaans", "Afrikaans+Adam", ...), in the
// order spd_list_synthesis_voices() returns them. It travels as that grid,
// {"languages": [[name, lang], ...], "variants": [...]}, because the expanded
// list is ~15000 voices, more than the environment can carry. Returns
// (name, lang) pairs in speech-dispatcher's order, or nullopt for a malformed
// grid.
inline std::optional<std::vector<std::pair<std::string, std::string>>>
ExpandSpeechdGrid(const nlohmann::json& grid) {
  if (!grid.is_object() || !grid.contains("languages") ||
      !grid["languages"].is_array() || !grid.contains("variants") ||
      !grid["variants"].is_array()) {
    return std::nullopt;
  }
  const auto& languages = grid["languages"];
  const auto& variants = grid["variants"];
  std::vector<std::pair<std::string, std::string>> voices;
  voices.reserve(languages.size() * (variants.size() + 1));
  for (const auto& language : languages) {
    if (!language.is_array() || language.size() != 2 ||
        !language[0].is_string() || !language[1].is_string()) {
      return std::nullopt;
    }
    const auto name = language[0].get<std::string>();
    const auto lang = language[1].get<std::string>();
    voices.emplace_back(name, lang);
    for (const auto& variant : variants) {
      if (!variant.is_string()) {
        return std::nullopt;
      }
      voices.emplace_back(name + "+" + variant.get<std::string>(), lang);
    }
  }
  return voices;
}

inline std::optional<std::vector<std::pair<std::string, std::string>>>
MSpeechdVoices() {
  const auto* grid = Find("voices:speechd");
  return grid ? ExpandSpeechdGrid(*grid) : std::nullopt;
}

// True while Camoucat owns the voice list, whatever its form: an empty or
// unusable list must mean "no voices", never "all of the host's".
inline bool SpoofsVoices() {
  return GetBool("voices:blockIfNotDefined") || Find("voices") ||
         Find("voices:speechd");
}

inline std::optional<
    std::vector<std::tuple<std::string, std::string, std::string, bool, bool>>>
MVoices() {
  const auto& data = GetJson();
  if (!data.contains("voices") || !data["voices"].is_array()) {
    return std::nullopt;
  }

  std::vector<std::tuple<std::string, std::string, std::string, bool, bool>>
      voices;
  for (const auto& voice : data["voices"]) {
    // Each voice must be a full object with all five fields. A bare string
    // (e.g. "Name:lang:type") or an object missing a field registers NOTHING
    // and would silently leave the host's native voices exposed, so warn
    // loudly instead of dropping it quietly.
    if (!voice.is_object() || !voice.contains("lang") ||
        !voice.contains("name") || !voice.contains("voiceUri") ||
        !voice.contains("isDefault") || !voice.contains("isLocalService")) {
      printf_stderr(
          "ERROR: 'voices' entry is not a complete object "
          "{lang,name,voiceUri,isDefault,isLocalService}; skipping: %s\n",
          voice.dump().c_str());
      continue;
    }

    voices.emplace_back(
        voice["lang"].get<std::string>(), voice["name"].get<std::string>(),
        voice["voiceUri"].get<std::string>(), voice["isDefault"].get<bool>(),
        voice["isLocalService"].get<bool>());
  }
  return voices;
}

}  // namespace MaskConfig