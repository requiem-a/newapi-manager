package upstream

import (
	"context"
	"errors"
	"net/url"
	"time"

	"github.com/go-rod/rod/lib/proto"

	"newapi-manager/internal/model"
)

type manualCheckinBrowser struct {
	cancel context.CancelFunc
	done   chan struct{}
}

func (c *Client) HasBrowserWorker() bool { return c.browserWorker != nil }

func (c *Client) OpenCheckinBrowser(request context.Context, site model.Site) error {
	if c.browserWorker == nil {
		return errors.New("远程浏览器未配置，请启动 browser 服务")
	}
	destination := site.CheckinURL
	if destination == "" {
		destination = site.Domain
	}
	pageURL, err := url.Parse(destination)
	if err != nil || pageURL.User != nil || pageURL.Hostname() == "" || (pageURL.Scheme != "http" && pageURL.Scheme != "https") {
		return errors.New("原站地址无效，请到站点设置里检查")
	}

	c.checkinBrowserMu.Lock()
	defer c.checkinBrowserMu.Unlock()
	if err := request.Err(); err != nil {
		return err
	}
	if previous := c.checkinBrowser; previous != nil {
		previous.cancel()
		<-previous.done
	}
	c.mu.Lock()
	if c.closed {
		c.mu.Unlock()
		return context.Canceled
	}
	c.browserOperations.Add(1)
	c.mu.Unlock()

	ctx, cancel := context.WithTimeout(c.life, 5*time.Minute)
	stopRequest := context.AfterFunc(request, cancel)
	defer stopRequest()
	browser, closeWorker, err := c.openSub2APIBrowser(ctx, site, "", false)
	if err != nil {
		cancel()
		c.browserOperations.Done()
		return err
	}
	open, cancelOpen := context.WithTimeout(ctx, 30*time.Second)
	page, err := browser.Context(open).Page(proto.TargetCreateTarget{URL: pageURL.String()})
	cancelOpen()
	if err != nil {
		closeWorker()
		cancel()
		c.browserOperations.Done()
		return errors.New("原站页面没能打开，请检查站点地址或代理后再试")
	}
	task := &manualCheckinBrowser{cancel: cancel, done: make(chan struct{})}
	c.checkinBrowser = task
	go func() {
		defer c.browserOperations.Done()
		defer close(task.done)
		defer closeWorker()
		defer cancel()
		defer page.Context(ctx).Close()
		<-ctx.Done()
	}()
	return nil
}
