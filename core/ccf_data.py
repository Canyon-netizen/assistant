# CCF 推荐国际学术会议和期刊 · A 类名单（**自动生成，勿手改**）
#
# 版本：第七版（2026 年），2026-03-31 发布，2026-04-09 勘误更新
# 官方页面：https://www.ccf.org.cn/Academic_Evaluation/By_category/
# 官方 PDF：https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F
# 生成器：scripts/release/gen_ccf_venues.py（带完整性自证，解析不全会直接失败）
# 条目数：A 类会议 58 个 / A 类期刊 36 个
#
# 为什么要自动生成（2026-10-06）
#   网上所有中文资料（含多处转载）都还写着 2022 版，其中有两条是错的：
#     · 「IJCAI 是 A 类」—— 第七版已把它降到 B 类（全文只出现一次，
#       位于某分节第 14 项、前一项是 NAACL）
#     · 「ICLR 继续陪跑，没有被收录」—— 第七版已经把 ICLR 收进 A 类
#   照旧名单判论文高低，会把 IJCAI 那批判成 A、把 ICLR 那批判成不是。
#   认一认错的比没有这个功能更糟。
#
# 字段：abbr=简称  full=全称（PDF 抽取时单词被连在一起，无空格）
#       old=「（原 XXX）」更名记录
#
# 匹配逻辑见 core/ccf_venues.py。**匹配不到就是匹配不到，不猜。**

CCF_A_CONF = [
    {
        'abbr': 'PPoPP',
        'full': 'ACMSIGPLANSymposiumonPrinciples&Practiceof ParallelProgramming',
        'old': '',
    },
    {
        'abbr': 'FAST',
        'full': 'USENIXConferenceonFileandStorageTechnologies',
        'old': '',
    },
    {
        'abbr': 'DAC',
        'full': 'DesignAutomationConference',
        'old': '',
    },
    {
        'abbr': 'HPCA',
        'full': 'IEEEInternationalSymposiumonHighPerformance ComputerArchitecture',
        'old': '',
    },
    {
        'abbr': 'MICRO',
        'full': 'IEEE/ACMInternationalSymposiumonMicroarchitecture IEEE/',
        'old': '',
    },
    {
        'abbr': 'SC',
        'full': 'InternationalConferenceforHighPerformance Computing,Networking,Storage,andAnalysis',
        'old': '',
    },
    {
        'abbr': 'ASPLOS',
        'full': 'InternationalConferenceonArchitecturalSupportfor ProgrammingLanguagesandOperatingSystems',
        'old': '',
    },
    {
        'abbr': 'ISCA',
        'full': 'InternationalSymposiumonComputerArchitecture IEEE/',
        'old': '',
    },
    {
        'abbr': 'ACMSIGOPSATC',
        'full': 'ACMSIGOPSAnnualTechnicalConference',
        'old': '（原USENIXATC） ',
    },
    {
        'abbr': 'EuroSys',
        'full': 'EuropeanConferenceonComputerSystems',
        'old': '',
    },
    {
        'abbr': 'HPDC',
        'full': 'TheInternationalACMSymposiumonHigh-Performance ParallelandDistributedComputing',
        'old': '',
    },
    {
        'abbr': 'SIGCOMM',
        'full': 'ACMInternationalConferenceonApplications,Technologies, Architectures,andProtocolsforComputerCommunication',
        'old': '',
    },
    {
        'abbr': 'MobiCom',
        'full': 'ACMInternationalConferenceonMobileComputingand Networking',
        'old': '',
    },
    {
        'abbr': 'INFOCOM',
        'full': 'IEEEInternationalConferenceonComputerCommunications',
        'old': '',
    },
    {
        'abbr': 'NSDI',
        'full': 'SymposiumonNetworkSystemDesignandImplementation',
        'old': '',
    },
    {
        'abbr': 'CCS',
        'full': 'ACMConferenceonComputerandCommunications Security',
        'old': '',
    },
    {
        'abbr': 'EUROCRYPT',
        'full': 'InternationalConferenceontheTheoryandApplications of CryptographicTechniques',
        'old': '',
    },
    {
        'abbr': 'S&P',
        'full': 'IEEESymposiumonSecurityandPrivacy',
        'old': '',
    },
    {
        'abbr': 'CRYPTO',
        'full': 'InternationalCryptologyConference',
        'old': '',
    },
    {
        'abbr': 'USENIXSecurity',
        'full': 'USENIXSecuritySymposium USENIX Association',
        'old': '',
    },
    {
        'abbr': 'NDSS',
        'full': 'NetworkandDistributedSystemSecuritySymposium',
        'old': '',
    },
    {
        'abbr': 'PLDI',
        'full': 'ACMSIGPLANConferenceonProgrammingLanguage DesignandImplementation',
        'old': '',
    },
    {
        'abbr': 'POPL',
        'full': 'ACMSIGPLAN-SIGACTSymposiumonPrinciplesof ProgrammingLanguages',
        'old': '',
    },
    {
        'abbr': 'FSE',
        'full': 'ACMInternationalConferenceontheFoundationsof SoftwareEngineering',
        'old': '',
    },
    {
        'abbr': 'SOSP',
        'full': 'ACMSymposiumonOperatingSystemsPrinciples',
        'old': '',
    },
    {
        'abbr': 'OOPSLA',
        'full': 'ConferenceonObject-OrientedProgrammingSystems, Languages,andApplications',
        'old': '',
    },
    {
        'abbr': 'ASE',
        'full': 'InternationalConferenceonAutomatedSoftwareEngineering IEEE/',
        'old': '',
    },
    {
        'abbr': 'ICSE',
        'full': 'InternationalConferenceonSoftwareEngineering IEEE/',
        'old': '',
    },
    {
        'abbr': 'ISSTA',
        'full': 'InternationalSymposiumonSoftwareTestingandAnalysis',
        'old': '',
    },
    {
        'abbr': 'OSDI',
        'full': 'USENIXSymposiumonOperatingSystemsDesignand Implementation',
        'old': '',
    },
    {
        'abbr': 'FM',
        'full': 'InternationalSymposiumonFormalMethods FME',
        'old': '',
    },
    {
        'abbr': 'SIGMOD',
        'full': 'ACMSIGMODConference',
        'old': '',
    },
    {
        'abbr': 'SIGKDD',
        'full': 'ACMSIGKDDConferenceonKnowledgeDiscoveryand DataMining',
        'old': '',
    },
    {
        'abbr': 'ICDE',
        'full': 'IEEEInternationalConferenceonDataEngineering',
        'old': '',
    },
    {
        'abbr': 'SIGIR',
        'full': 'InternationalACMSIGIRConferenceonResearchand DevelopmentinInformationRetrieval',
        'old': '',
    },
    {
        'abbr': 'VLDB',
        'full': 'InternationalConferenceonVeryLargeDataBases Morgan Kaufmann/',
        'old': '',
    },
    {
        'abbr': 'STOC',
        'full': 'ACMSymposiumontheTheoryofComputing',
        'old': '',
    },
    {
        'abbr': 'SODA',
        'full': 'ACM-SIAMSymposiumonDiscreteAlgorithms',
        'old': '',
    },
    {
        'abbr': 'CAV',
        'full': 'InternationalConferenceonComputerAidedVerification',
        'old': '',
    },
    {
        'abbr': 'FOCS',
        'full': 'IEEEAnnualSymposiumonFoundationsofComputer Science',
        'old': '',
    },
    {
        'abbr': 'LICS',
        'full': 'ACM/IEEESymposiumonLogicinComputerScience',
        'old': '',
    },
    {
        'abbr': 'ACMMM',
        'full': 'ACMInternationalConferenceonMultimedia',
        'old': '',
    },
    {
        'abbr': 'SIGGRAPH',
        'full': 'ACMSpecialInterestGrouponComputerGraphics',
        'old': '',
    },
    {
        'abbr': 'VR',
        'full': 'IEEEConferenceonVirtualRealityand3DUserInterfaces （原IEEEVirtualReality）',
        'old': '',
    },
    {
        'abbr': 'IEEEVIS',
        'full': 'IEEEVisualizationConference',
        'old': '',
    },
    {
        'abbr': 'AAAI',
        'full': 'AAAIConferenceonArtificialIntelligence',
        'old': '',
    },
    {
        'abbr': 'NeurIPS',
        'full': 'ConferenceonNeuralInformationProcessingSystems MITPress',
        'old': '',
    },
    {
        'abbr': 'ACL',
        'full': 'AnnualMeetingoftheAssociationforComputational Linguistics ACL',
        'old': '',
    },
    {
        'abbr': 'CVPR',
        'full': 'IEEE/CVFComputerVisionandPatternRecognition Conference',
        'old': '',
    },
    {
        'abbr': 'ICCV',
        'full': 'InternationalConferenceonComputerVision',
        'old': '',
    },
    {
        'abbr': 'ICML',
        'full': 'InternationalConferenceonMachineLearning',
        'old': '',
    },
    {
        'abbr': 'ICLR',
        'full': 'InternationalConferenceonLearningRepresentations',
        'old': '',
    },
    {
        'abbr': 'CSCW',
        'full': 'ACMConferenceOnComputer-SupportedCooperative WorkAndSocialComputing',
        'old': '',
    },
    {
        'abbr': 'CHI',
        'full': 'ACMConferenceonHumanFactorsinComputing Systems',
        'old': '',
    },
    {
        'abbr': 'UbiComp',
        'full': 'ACMinternationaljointconferenceonPervasiveand UbiquitousComputing',
        'old': '',
    },
    {
        'abbr': 'UIST',
        'full': 'ACMSymposiumonUserInterfaceSoftwareand Technology',
        'old': '',
    },
    {
        'abbr': 'WWW',
        'full': 'TheWebConference （原InternationalWorldWideWebConference）',
        'old': '',
    },
    {
        'abbr': 'RTSS',
        'full': 'IEEEReal-TimeSystemsSymposium',
        'old': '',
    },
]

CCF_A_JOURNAL = [
    {
        'abbr': 'TOCS',
        'full': 'ACMTransactionsonComputerSystems',
        'old': '',
    },
    {
        'abbr': 'TOS',
        'full': 'ACMTransactionsonStorage',
        'old': '',
    },
    {
        'abbr': 'TCAD',
        'full': 'IEEETransactionsonComputer-AidedDesignofIntegrated CircuitsandSystems',
        'old': '',
    },
    {
        'abbr': 'TC',
        'full': 'IEEETransactionsonComputers',
        'old': '',
    },
    {
        'abbr': 'TPDS',
        'full': 'IEEETransactionsonParallelandDistributedSystems',
        'old': '',
    },
    {
        'abbr': 'TACO',
        'full': 'ACMTransactionsonArchitectureandCodeOptimization',
        'old': '',
    },
    {
        'abbr': 'JSAC',
        'full': 'IEEEJournalonSelectedAreasinCommunications',
        'old': '',
    },
    {
        'abbr': 'TMC',
        'full': 'IEEETransactionsonMobileComputing',
        'old': '',
    },
    {
        'abbr': 'TON',
        'full': 'IEEETransactionsonNetworking （原IEEE/ACMTransactionsonNetworking）',
        'old': '',
    },
    {
        'abbr': 'TDSC',
        'full': 'IEEETransactionsonDependableandSecureComputing',
        'old': '',
    },
    {
        'abbr': 'TIFS',
        'full': 'IEEETransactionsonInformationForensicsandSecurity',
        'old': '',
    },
    {
        'abbr': 'TOPLAS',
        'full': 'ACMTransactionsonProgrammingLanguagesand Systems',
        'old': '',
    },
    {
        'abbr': 'TOSEM',
        'full': 'ACMTransactionsonSoftwareEngineeringand Methodology',
        'old': '',
    },
    {
        'abbr': 'TSE',
        'full': 'IEEETransactionsonSoftwareEngineering',
        'old': '',
    },
    {
        'abbr': 'TSC',
        'full': 'IEEETransactionsonServicesComputing',
        'old': '',
    },
    {
        'abbr': 'TODS',
        'full': 'ACMTransactionsonDatabaseSystems',
        'old': '',
    },
    {
        'abbr': 'TOIS',
        'full': 'ACMTransactionsonInformationSystems',
        'old': '',
    },
    {
        'abbr': 'TKDE',
        'full': 'IEEETransactionsonKnowledgeandDataEngineering',
        'old': '',
    },
    {
        'abbr': 'VLDBJ',
        'full': 'TheVLDBJournal',
        'old': '',
    },
    {
        'abbr': 'TIT',
        'full': 'IEEETransactionsonInformationTheory',
        'old': '',
    },
    {
        'abbr': 'IANDC',
        'full': 'InformationandComputation',
        'old': '',
    },
    {
        'abbr': 'SICOMP',
        'full': 'SIAMJournalonComputing',
        'old': '',
    },
    {
        'abbr': 'TOG',
        'full': 'ACMTransactionsonGraphics',
        'old': '',
    },
    {
        'abbr': 'TIP',
        'full': 'IEEETransactionsonImageProcessing',
        'old': '',
    },
    {
        'abbr': 'TVCG',
        'full': 'IEEETransactionsonVisualizationandComputer Graphics',
        'old': '',
    },
    {
        'abbr': 'TMM',
        'full': 'IEEETransactionsonMultimedia',
        'old': '',
    },
    {
        'abbr': 'AI',
        'full': 'ArtificialIntelligence',
        'old': '',
    },
    {
        'abbr': 'TPAMI',
        'full': 'IEEETransactionsonPatternAnalysisandMachine Intelligence',
        'old': '',
    },
    {
        'abbr': 'IJCV',
        'full': 'InternationalJournalofComputerVision',
        'old': '',
    },
    {
        'abbr': 'JMLR',
        'full': 'JournalofMachineLearningResearch MITPress',
        'old': '',
    },
    {
        'abbr': 'TOCHI',
        'full': 'ACMTransactionsonComputer-HumanInteraction',
        'old': '',
    },
    {
        'abbr': 'IJHCS',
        'full': 'InternationalJournalofHuman-ComputerStudies',
        'old': '',
    },
    {
        'abbr': 'JACM',
        'full': 'JournaloftheACM',
        'old': '',
    },
    {
        'abbr': 'Proc.IEEE',
        'full': 'ProceedingsoftheIEEE',
        'old': '',
    },
    {
        'abbr': 'SCIS',
        'full': 'ScienceChinaInformationSciences ScienceinChina Press/',
        'old': '',
    },
    {
        'abbr': 'Bioinformatics',
        'full': 'Bioinformatics OxfordUniversity Press',
        'old': '',
    },
]

CCF_EDITION = '第七版（2026 年），2026-03-31 发布，2026-04-09 勘误更新'
CCF_SOURCE_URL = 'https://www.ccf.org.cn/ccf/contentcore/resource/download?ID=112CF3BF7E1140ACEB271ADAED12A67ADFABB8FF099E40C2759502A85C8A281F'
CCF_SOURCE_PAGE = 'https://www.ccf.org.cn/Academic_Evaluation/By_category/'
