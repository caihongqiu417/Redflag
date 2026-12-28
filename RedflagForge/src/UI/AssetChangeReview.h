#pragma once

#include <filesystem>
#include <future>
#include <string>
#include <vector>
#include <yaml-cpp/yaml.h>

namespace Redflag
{
    /* 创作审查面板只保存选中的提案。定时刷新时，单条损坏的记录仍可按编号查找。 */
    class AssetChangeReview
    {
      public:
        void Select(const std::string& id);

        // 点击“查看两局对照”时返回案例编号，交给创作记录页打开。
        std::string Draw();

      private:
        struct Item
        {
            std::string ID, Title;
        };

        void Refresh();
        void StartTask(bool preview, bool undo);

        std::vector<Item> m_Items;
        std::filesystem::path m_Project;
        std::string m_ID, m_Version, m_PreviewVersion, m_Message;
        YAML::Node m_Record;
        std::future<YAML::Node> m_Task;
        double m_NextPoll = 0;
    };
} // namespace Redflag
