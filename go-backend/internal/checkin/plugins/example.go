package plugins

/*
在本目录添加文件和签到方式，例如 example.go。

	import (
		"context"

		"newapi-manager/internal/checkin"
		"newapi-manager/internal/model"
	)

	type exampleProvider struct{ deps checkin.Deps }

	func (exampleProvider) Name() string { return "example" }

	func (p exampleProvider) Checkin(
		ctx context.Context,
		site model.Site,
		account model.Account,
	) (checkin.Result, error) {
		// 用站点支持的正常签到接口，并核对上游已确认的结果。
		// 需要用户验证时返回 manual，让用户在原站完成。
		return checkin.Result{Status: "manual", Message: "请到原站完成签到"}, nil
	}

在 plugins.go 的 RegisterAll 添加 exampleProvider{deps}。
重新构建后，站点表单会从注册表读取这个名称。
*/
