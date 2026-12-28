#include "rfpch.h"
#include "AssetChangeReview.h"
#include "../ForgeTool.h"
#include "Redflag/Utils/FileSystem.h"
#include <imgui.h>

namespace Redflag
{
    namespace fs = std::filesystem;

    //========== 读取修改记录 ==========

    static bool CanReview(const YAML::Node& row, const std::string& id)
    {
        if (!row.IsMap() || row["id"].as<std::string>("") != id)
            return false;

        const std::string state = row["state"].as<std::string>("");
        if (state != "proposed" && state != "applied" && state != "undone")
            return false;
        if (row["trial"])
        {
            const YAML::Node assets = row["base"];
            if (state != "applied" || row["trial"].as<std::string>("").empty() || !assets.IsMap() || !assets.size())
                return false;
        }

        const YAML::Node edits = row["operations"];
        if (!edits.IsSequence() || !edits.size())
            return false;
        for (const YAML::Node& edit : edits)
        {
            if (!edit.IsMap() || !edit["asset"].IsScalar() || !edit["before"] || !edit["after"])
                return false;
            if (!edit["field"].IsSequence() || !edit["field"].size())
                return false;
        }
        return true;
    }

    static std::string FieldName(const YAML::Node& steps)
    {
        std::string field;
        for (const YAML::Node& step : steps)
        {
            if (!field.empty()) field += " / ";
            if (step.IsScalar())
                field += step.Scalar();
            else if (step.IsMap() && step.size() == 1)
            {
                const auto match = step.begin();
                field += match->first.Scalar() + " = " + match->second.Scalar();
            }
        }
        return field;
    }

    void AssetChangeReview::Select(const std::string& id)
    {
        m_ID = id;
        m_Record.reset();
        m_Version.clear();
        m_NextPoll = 0;
        m_Message.clear();
    }

    void AssetChangeReview::Refresh()
    {
        const char* project = std::getenv("REDFLAG_PROJECT");
        m_Project = project && *project ? fs::absolute(fs::u8path(project)) : fs::current_path();

        // 先清掉上次看到的内容。文件暂时读不到时，不能继续用旧按钮保存。
        m_Record.reset();
        m_Version.clear();
        m_Items.clear();

        const fs::path root = m_Project / "captures/changes";
        std::error_code error;
        for (const auto& entry : fs::directory_iterator(root, error))
        {
            // 有时只剩下修改前后的文件，仍要让作者找到这笔修改。
            const fs::path& folder = entry.path();
            if (!fs::exists(folder / "change.json", error) && !fs::exists(folder / "0.before", error) &&
                !fs::exists(folder / "0.after", error))
                continue;

            const std::string id = folder.filename().u8string();
            m_Items.push_back({id, "无法读取 · " + id});
        }
        std::sort(m_Items.begin(), m_Items.end(), [](const Item& a, const Item& b) { return a.ID < b.ID; });

        const bool first = m_ID.empty();
        for (Item& item : m_Items)
        {
            try
            {
                // 用同一份原文显示字段并计算版本，保留文件的换行。
                const fs::path file = root / fs::u8path(item.ID) / "change.json";
                std::ifstream stream(file, std::ios::binary);
                if (!stream) continue;
                const std::string bytes(std::istreambuf_iterator<char>(stream), {});
                const YAML::Node row = YAML::Load(bytes);
                if (!CanReview(row, item.ID)) continue;

                item.Title = row["intent"].as<std::string>(item.ID);
                if (row["trial"])
                    item.Title = "复测未确认 · " + item.Title;

                // 只在首次打开时优先选中试改。作者指定了编号，就等那一份恢复。
                if (first && (m_ID.empty() || row["trial"]))
                    m_ID = item.ID;
                if (item.ID != m_ID) continue;

                m_Record.reset(row);
                m_Version = FileSystem::Sha256(bytes.data(), bytes.size());
            }
            catch (const YAML::Exception&)
            {
                // 写到一半的文件在下次刷新时重读，其他提案仍可查看。
                continue;
            }
        }
        if (m_ID.empty() && !m_Items.empty())
            m_ID = m_Items.front().ID;
    }

    //========== 预览、应用与撤销 ==========

    void AssetChangeReview::StartTask(bool preview, bool undo)
    {
        YAML::Node request;
        request["action"] = preview ? "preview-asset-change" : "asset-change";
        request["project"] = m_Project.u8string();
        request["change"] = m_ID;
        request["version"] = m_Version;
        request["undo"] = undo;

        // 读场景和核对字段放到后台。面板仍会刷新，返回时只展示同一份提案的预览。
        m_PreviewVersion = preview ? m_Version : "";
        m_Message = preview ? "正在核对项目文件…" : "正在保存…";
        m_Task = std::async(std::launch::async, RunForgeTool, "forge_review.py", request);
    }

    std::string AssetChangeReview::Draw()
    {
        try
        {
            if (m_Task.valid() && m_Task.wait_for(std::chrono::seconds(0)) == std::future_status::ready)
            {
                const YAML::Node result = m_Task.get();
                if (m_PreviewVersion.empty())
                {
                    m_Message = result["error"] ? result["error"].Scalar() : "文件已保存。重新打开该资产后可以看到修改。";
                    m_Version.clear();
                }
                else if (m_PreviewVersion == m_Version)
                    m_Message = result["error"] ? result["error"].Scalar() : result["message"].Scalar();

                m_NextPoll = 0;
            }

            bool changed = false;
            if (ImGui::GetTime() >= m_NextPoll)
            {
                const std::string previous = m_Version;
                Refresh();
                changed = !previous.empty() && previous != m_Version;
                if (changed)
                    m_Message = "修改记录已更新，请重新核对原值和新值。";
                m_NextPoll = ImGui::GetTime() + 1;
            }
            if (m_Items.empty() && m_ID.empty())
            {
                ImGui::TextWrapped("还没有待审的资产修改。用 propose_asset_change 选好资产和字段后，可在这里检查并保存。");
                return {};
            }
            ImGui::BeginDisabled(m_Task.valid());
            ImGui::SetNextItemWidth(-ImGui::CalcTextSize("修改记录").x - ImGui::GetStyle().ItemInnerSpacing.x);
            const std::string title = m_Record.IsMap() ? m_Record["intent"].as<std::string>(m_ID) : "选择修改";
            if (ImGui::BeginCombo("修改记录", title.c_str()))
            {
                for (const Item& item : m_Items)
                    if (ImGui::Selectable((item.Title + "##" + item.ID).c_str(), item.ID == m_ID))
                        Select(item.ID);
                ImGui::EndCombo();
            }
            if (m_Record.IsMap() && ImGui::IsItemHovered())
                ImGui::SetTooltip("%s", title.c_str());
            ImGui::EndDisabled();
            if (!m_Record.IsMap())
            {
                if (m_NextPoll > 0 && !m_ID.empty())
                    ImGui::TextWrapped("无法读取 captures/changes/%s/change.json。请核对原文件，或选择其他修改。", m_ID.c_str());
                return {};
            }

            const std::string state = m_Record["state"].as<std::string>();
            const bool applied = state == "applied";
            const bool trial = m_Record["trial"].IsDefined();
            if (trial)
            {
                ImGui::TextColored(ImVec4(1.0f, 0.78f, 0.42f, 1.0f), "复测未确认");
                ImGui::TextWrapped("新值已写入文件。若试玩中断，可以在这里撤销。下一轮自动调参也会先恢复原值。");
                ImGui::TextDisabled("原局  %s", m_Record["trial"].Scalar().c_str());
            }
            else if (m_Record["verified_by"])
            {
                ImGui::TextUnformatted("已通过复测");
                ImGui::SameLine();
                if (ImGui::Button("查看两局对照")) return m_Record["verified_by"].Scalar();
            }
            else
                ImGui::Text("状态  %s", applied ? "已应用" : state == "undone" ? "已撤销" : "待应用");

            int fieldIndex = 0;
            for (const auto& edit : m_Record["operations"])
            {
                ImGui::Separator();
                ImGui::TextWrapped("%s", edit["asset"].as<std::string>().c_str());
                ImGui::TextWrapped("%s", FieldName(edit["field"]).c_str());
                ImGui::PushID(fieldIndex++);
                if (ImGui::BeginTable("修改值", 2, ImGuiTableFlags_SizingStretchSame | ImGuiTableFlags_BordersInnerV))
                {
                    ImGui::TableNextColumn();
                    ImGui::TextDisabled(applied ? "撤销前应为" : "原值");
                    ImGui::TextWrapped("%s", YAML::Dump(edit[applied ? "after" : "before"]).c_str());
                    ImGui::TableNextColumn();
                    ImGui::TextDisabled(applied ? "撤销后" : "新值");
                    ImGui::TextWrapped("%s", YAML::Dump(edit[applied ? "before" : "after"]).c_str());
                    ImGui::EndTable();
                }
                if (edit["reason"])
                    ImGui::TextWrapped("修改理由  %s", edit["reason"].Scalar().c_str());
                if (edit["evidence"] && edit["evidence"].size() && ImGui::TreeNode("查看依据"))
                {
                    for (const YAML::Node& source : edit["evidence"])
                        ImGui::TextWrapped("%s", source.Scalar().c_str());
                    ImGui::TreePop();
                }
                ImGui::PopID();
            }

            ImGui::Spacing();
            // 按下和松开之间若换了内容，让这次点击失效。
            ImGui::BeginDisabled(m_Task.valid() || changed);
            const char* action = trial ? "撤销这次试改" : applied ? "撤销这次修改" : "应用到项目文件";
            const ImGuiStyle& style = ImGui::GetStyle();
            const float width = ImGui::CalcTextSize(action).x + style.FramePadding.x * 2 + style.ItemSpacing.x;
            const bool preview = ImGui::Button("预览文件改动");
            if (ImGui::GetContentRegionAvail().x >= ImGui::GetItemRectSize().x + width)
                ImGui::SameLine();
            if (ImGui::Button(action) || preview)
                StartTask(preview, applied);
            ImGui::EndDisabled();
            if (!m_Message.empty()) ImGui::TextWrapped("%s", m_Message.c_str());
        }
        catch (const std::exception& error)
        {
            ImGui::TextWrapped("%s", error.what());
        }
        return {};
    }
} // namespace Redflag
