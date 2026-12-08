package plugins

import (
	"context"

	"newapi-manager/internal/checkin"
	"newapi-manager/internal/model"
	"newapi-manager/internal/upstream"
)

func RegisterAll(reg *checkin.Registry, deps checkin.Deps) error {
	providers := []checkin.Provider{
		newAPI{deps.HTTP},
		agentRouter{deps.HTTP},
		browserClick{deps.BrowserClick},
		manual{},
	}
	for _, provider := range providers {
		if err := reg.Register(provider); err != nil {
			return err
		}
	}
	return nil
}

type agentRouter struct{ client *upstream.Client }

func (agentRouter) Name() string { return "agentrouter" }

func (p agentRouter) Checkin(ctx context.Context, site model.Site, account model.Account) (checkin.Result, error) {
	return checkin.ResultFromHTTP(p.client.Checkin(ctx, site, account, ""))
}

type browserClick struct {
	click func(context.Context, model.Site, model.Account) (string, string, error)
}

func (browserClick) Name() string { return "browser_click" }

func (p browserClick) Checkin(ctx context.Context, site model.Site, account model.Account) (checkin.Result, error) {
	status, message, err := p.click(ctx, site, account)
	return checkin.Result{Status: status, Message: message}, err
}

type manual struct{}

func (manual) Name() string { return "manual" }

func (manual) Checkin(context.Context, model.Site, model.Account) (checkin.Result, error) {
	return checkin.Result{Status: "manual", Message: "请在原站完成签到后确认"}, nil
}
