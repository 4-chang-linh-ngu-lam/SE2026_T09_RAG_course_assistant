export const sidebars = {
  "STUDENT": [
    [
      "Trang chủ",
      "s.home"
    ],
    [
      "Lớp học của tôi",
      "s.classes"
    ],
    [
      "Lịch học",
      "account.calendar"
    ],
    [
      "Thông báo",
      "account.notifications"
    ],
    [
      "Ghi chú & Đã lưu",
      "s.notes"
    ],
    [
      "Hồ sơ và bảo mật",
      "account.profile"
    ]
  ],
  "LECTURER": [
    [
      "Tổng quan giảng dạy",
      "t.home"
    ],
    [
      "Lớp phụ trách",
      "t.classes"
    ],
    [
      "Thư viện tài liệu",
      "t.library"
    ],
    [
      "Lịch dạy & Sự kiện",
      "account.calendar"
    ],
    [
      "Thông báo",
      "account.notifications"
    ],
    [
      "Hồ sơ và bảo mật",
      "account.profile"
    ]
  ],
  "ADMIN": [
    [
      "Tài khoản",
      "a.accounts"
    ],
    [
      "Nhập danh sách",
      "a.importNew"
    ],
    [
      "Danh mục học vụ",
      "a.catalog"
    ],
    [
      "Lớp hành chính",
      "a.homerooms"
    ],
    [
      "Lớp môn học",
      "a.classes"
    ],
    [
      "Yêu cầu dữ liệu",
      "a.dataRequests"
    ],
    [
      "Nhật ký hệ thống",
      "a.audit"
    ],
    [
      "Báo cáo",
      "a.reports"
    ],
    [
      "Hồ sơ và bảo mật",
      "account.profile"
    ]
  ]
} as const;
export const classTabs = {
  "STUDENT": [
    [
      "Tổng quan",
      "s.overview"
    ],
    [
      "Bảng tin",
      "s.feed"
    ],
    [
      "Tài liệu",
      "s.documents"
    ],
    [
      "Hỏi Lumi",
      "s.tutor"
    ],
    [
      "Luyện tập",
      "s.practice"
    ],
    [
      "Kiểm tra",
      "s.assessments"
    ],
    [
      "Bài tập",
      "s.assignments"
    ],
    [
      "Lịch học",
      "s.calendar"
    ],
    [
      "Tiến độ",
      "s.progress"
    ]
  ],
  "LECTURER": [
    [
      "Tổng quan",
      "t.overview"
    ],
    [
      "Bảng tin",
      "t.feed"
    ],
    [
      "Tài liệu",
      "t.documents"
    ],
    [
      "Hỏi Lumi",
      "t.tutor"
    ],
    [
      "Hoạt động học tập",
      "t.activities"
    ],
    [
      "Chấm bài",
      "t.gradingQueue"
    ],
    [
      "Lịch học",
      "t.calendar"
    ],
    [
      "Thống kê",
      "t.analytics"
    ]
  ]
} as const;

export const classTabGroups = {
  STUDENT: [
    {
      label: 'Lớp học',
      items: [
        ['Tổng quan', 's.overview'],
        ['Bảng tin', 's.feed'],
      ],
    },
    {
      label: 'Học liệu & AI',
      items: [
        ['Tài liệu', 's.documents'],
        ['Hỏi Lumi', 's.tutor'],
      ],
    },
    {
      label: 'Bài học & Kiểm tra',
      items: [
        ['Luyện tập', 's.practice'],
        ['Kiểm tra', 's.assessments'],
        ['Bài tập', 's.assignments'],
      ],
    },
    {
      label: 'Theo dõi',
      items: [
        ['Lịch học', 's.calendar'],
        ['Tiến độ', 's.progress'],
      ],
    },
  ],
  LECTURER: [
    {
      label: 'Lớp học',
      items: [
        ['Tổng quan', 't.overview'],
        ['Bảng tin', 't.feed'],
      ],
    },
    {
      label: 'Học liệu & AI',
      items: [
        ['Tài liệu', 't.documents'],
        ['Hỏi Lumi', 't.tutor'],
      ],
    },
    {
      label: 'Giảng dạy & Chấm bài',
      items: [
        ['Hoạt động học tập', 't.activities'],
        ['Chấm bài', 't.gradingQueue'],
      ],
    },
    {
      label: 'Theo dõi',
      items: [
        ['Lịch học', 't.calendar'],
        ['Thống kê', 't.analytics'],
      ],
    },
  ],
} as const;

export const adminSidebarGroups = [
  {
    label: 'Người dùng',
    items: [
      ['Tài khoản', 'a.accounts'],
      ['Nhập danh sách', 'a.importNew'],
    ],
  },
  {
    label: 'Học vụ & Lớp',
    items: [
      ['Danh mục học vụ', 'a.catalog'],
      ['Lớp hành chính', 'a.homerooms'],
      ['Lớp môn học', 'a.classes'],
    ],
  },
  {
    label: 'Quản trị & Báo cáo',
    items: [
      ['Yêu cầu dữ liệu', 'a.dataRequests'],
      ['Nhật ký hệ thống', 'a.audit'],
      ['Báo cáo', 'a.reports'],
    ],
  },
] as const;
